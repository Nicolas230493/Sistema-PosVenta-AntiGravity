/*
 * SPEC-38 §3.2: errores del navegador al Centro de diagnóstico.
 *
 * - window.onerror y unhandledrejection (POS y pantallas principales) se mandan a
 *   /api/diagnostico/client-error/ con mensaje, stack, pantalla (sin la búsqueda), equipo y versión.
 * - Sin conexión se guardan en IndexedDB (máximo 50, los más nuevos) y se envían al reconectar.
 *   Cada error lleva un event_id: si el envío se repite, el servidor no lo cuenta dos veces.
 * - Un mismo error se envía como mucho una vez por minuto por equipo.
 * - Nunca se manda el carrito ni datos de clientes: solo el error.
 *
 * window.ImpulsoErrors.report(kind, message, stack): para fallas que el código detecta por su cuenta
 * ('print' = impresora térmica, 'sync' = sincronización, 'js' = otros).
 */
(function (root) {
    'use strict';

    const DB_NAME = 'impulso-diagnostico';
    const STORE = 'errores';
    const MAX_QUEUE = 50;
    const SAME_ERROR_MS = 60000;
    const lastSent = new Map();
    let store = null;
    let flushing = false;

    function idbStore() {
        let opening = null;
        function open() {
            if (!opening) {
                opening = new Promise((resolve, reject) => {
                    const request = root.indexedDB.open(DB_NAME, 1);
                    request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: 'event_id' });
                    request.onsuccess = () => resolve(request.result);
                    request.onerror = () => reject(request.error);
                });
            }
            return opening;
        }
        function run(mode, action) {
            return open().then((db) => new Promise((resolve, reject) => {
                const tx = db.transaction(STORE, mode);
                const request = action(tx.objectStore(STORE));
                tx.oncomplete = () => resolve(request && request.result);
                tx.onerror = () => reject(tx.error);
            }));
        }
        return {
            all: () => run('readonly', (s) => s.getAll()).then((rows) => rows || []),
            put: (item) => run('readwrite', (s) => s.put(item)),
            remove: (id) => run('readwrite', (s) => s.delete(id)),
        };
    }

    function memoryStore() {
        const items = new Map();
        return {
            all: async () => [...items.values()],
            put: async (item) => { items.set(item.event_id, item); },
            remove: async (id) => { items.delete(id); },
        };
    }

    function getStore() {
        if (!store) {
            try { store = root.indexedDB ? idbStore() : memoryStore(); } catch (e) { store = memoryStore(); }
        }
        return store;
    }

    function deviceId() {
        try { return root.localStorage.getItem('impulso-device-id') || ''; } catch (e) { return ''; }
    }

    function uid() {
        if (root.crypto && root.crypto.randomUUID) return root.crypto.randomUUID();
        return `e-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
    }

    function csrfToken() {
        const doc = root.document;
        if (!doc) return '';
        const input = doc.querySelector('input[name="csrfmiddlewaretoken"]');
        if (input && input.value) return input.value;
        const meta = doc.querySelector('meta[name="csrf-token"]');
        return meta ? meta.content : '';
    }

    async function trim(target) {
        const items = await target.all();
        if (items.length <= MAX_QUEUE) return;
        items.sort((a, b) => (a.at < b.at ? -1 : 1));
        for (const item of items.slice(0, items.length - MAX_QUEUE)) await target.remove(item.event_id);
    }

    async function flush() {
        const url = root.IMPULSO_CLIENT_ERROR_URL;
        if (flushing || !url || !root.navigator.onLine) return;
        flushing = true;
        try {
            const target = getStore();
            for (const item of await target.all()) {
                let response;
                try {
                    response = await root.fetch(url, {
                        method: 'POST',
                        credentials: 'same-origin',
                        keepalive: true,
                        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
                        body: JSON.stringify(item),
                    });
                } catch (e) {
                    break;  // sin red: se reintenta al reconectar
                }
                // Aceptado o descartado por el servidor (datos inválidos): sale de la cola.
                // Límite (429), sesión vencida o servidor caído: queda para después.
                if (response.ok || response.status === 400 || response.status === 413) {
                    await target.remove(item.event_id);
                } else {
                    break;
                }
            }
        } finally {
            flushing = false;
        }
    }

    async function report(kind, message, stack) {
        const text = String(message || '').slice(0, 500).trim();
        if (!text || text === 'Script error.') return;  // errores de otros dominios: sin datos útiles
        const firstLine = String(stack || '').split('\n')[0];
        const key = `${kind}|${text}|${firstLine}`;
        const now = Date.now();
        if (lastSent.has(key) && now - lastSent.get(key) < SAME_ERROR_MS) return;
        lastSent.set(key, now);
        const item = {
            event_id: uid(),
            kind: ['js', 'print', 'sync'].includes(kind) ? kind : 'js',
            message: text,
            stack: String(stack || '').slice(0, 4000),
            url: root.location ? root.location.pathname : '',
            device_id: deviceId(),
            version: root.IMPULSO_VERSION || '',
            at: new Date().toISOString(),
        };
        try {
            const target = getStore();
            await target.put(item);
            await trim(target);
        } catch (e) {
            return;  // nunca romper la pantalla por informar un error
        }
        if (root.navigator.onLine) await flush();
    }

    const api = { report, flush, _setStore(custom) { store = custom; } };
    root.ImpulsoErrors = api;

    if (typeof root.addEventListener === 'function') {
        root.addEventListener('error', (event) => {
            if (!event || !event.message) return;  // recursos que no cargan (imágenes): no son errores de código
            const where = event.filename ? ` (${String(event.filename).split('?')[0]}:${event.lineno || 0})` : '';
            report('js', `${event.message}${where}`, event.error && event.error.stack);
        });
        root.addEventListener('unhandledrejection', (event) => {
            const reason = event && event.reason;
            report('js', `Promesa rechazada: ${reason && reason.message ? reason.message : String(reason)}`,
                reason && reason.stack);
        });
        root.addEventListener('online', () => { flush(); });
        root.addEventListener('load', () => { flush(); });
    }

    if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
