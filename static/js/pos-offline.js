/*
 * SPEC-SYNC-05 / SPEC-PWA-11: POS offline-first.
 * - IndexedDB "ImpulsoPOS_DB":
 *   · catalog_cache: copia local del catálogo (id, name, sku, price, unit, stock).
 *   · offline_sales_queue: ventas sin conexión (client_uuid, items, payments, total_amount, created_at).
 * - Semáforo en la barra superior: Conectado / Modo Sin Conexión / X ventas por sincronizar.
 * - Sincronización contra /api/sales/sync/ al volver la conexión, cada 30 s y con "Sincronizar ahora".
 */
(function () {
    'use strict';

    const cfg = window.POS_OFFLINE_CONFIG || {};
    const DB_NAME = 'ImpulsoPOS_DB';
    const DB_VERSION = cfg.secure ? 2 : undefined;
    const CATALOG_STORE = 'catalog_cache';
    const QUEUE_STORE = 'offline_sales_queue';
    const LEGACY_DB_NAME = 'impulso-pos';  // SPEC-SYNC-05 (v1), se migra y elimina
    const SALE_TIMEOUT_MS = 10000;
    const SYNC_BATCH_SIZE = 10;
    const SYNC_INTERVAL_MS = 30000;
    const CATALOG_STAMP_KEY = 'impulso-pos-catalog-stamp';

    function catalogStamp() {
        try { return JSON.parse(localStorage.getItem(CATALOG_STAMP_KEY) || 'null') || {}; }
        catch (e) { return {}; }
    }

    const form = document.getElementById('pos-form');
    const ui = {
        netBadge: document.getElementById('pos-net-badge'),
        netText: document.getElementById('pos-net-text'),
        pendingBadge: document.getElementById('pos-pending-badge'),
        pendingText: document.getElementById('pos-pending-text'),
        syncButton: document.getElementById('pos-sync-now'),
        errorAlert: document.getElementById('offline-indicator'),
        errorText: document.getElementById('offline-indicator-text'),
    };
    if (!form || !('indexedDB' in window)) return;

    let syncing = false;
    let submitting = false;
    let secureContext = null;
    let secureOwner = null;
    let identityActive = true;
    let retryTimer = null;
    let authBlocked = false;
    const contextKey = 'impulso-offline-context';
    let syncError = '';  // último error de sincronización a nivel lote (sesión vencida, 403, 5xx)

    // ---------- IndexedDB ----------
    function openDB() {
        return new Promise((resolve, reject) => {
            const request = DB_VERSION ? indexedDB.open(DB_NAME, DB_VERSION) : indexedDB.open(DB_NAME);
            request.onupgradeneeded = () => {
                const db = request.result;
                if (!db.objectStoreNames.contains(CATALOG_STORE)) {
                    db.createObjectStore(CATALOG_STORE, { keyPath: 'id' });
                }
                if (!db.objectStoreNames.contains(QUEUE_STORE)) {
                    db.createObjectStore(QUEUE_STORE, { keyPath: 'client_uuid' });
                }
                if (cfg.secure) {
                    const store = request.transaction.objectStore(QUEUE_STORE);
                    for (const key of ['operator_id', 'terminal_id', 'cash_session_id', 'queue_state', 'created_at_client']) {
                        if (!store.indexNames.contains(key)) store.createIndex(key, key);
                    }
                }
            };
            request.onsuccess = () => resolve(request.result);
            request.onerror = () => reject(request.error);
        });
    }

    async function withStore(storeName, mode, fn) {
        const db = await openDB();
        return new Promise((resolve, reject) => {
            const tx = db.transaction(storeName, mode);
            const store = tx.objectStore(storeName);
            let result;
            let callbackError;
            Promise.resolve().then(() => fn(store)).then((value) => {
                result = value;
            }).catch((error) => {
                callbackError = error;
                try { tx.abort(); } catch (abortError) { reject(error); }
            });
            tx.oncomplete = () => { db.close(); resolve(result); };
            tx.onerror = () => { db.close(); reject(tx.error); };
            tx.onabort = () => { db.close(); reject(callbackError || tx.error); };
        });
    }

    function requestToPromise(request) {
        return new Promise((resolve, reject) => {
            request.onsuccess = () => resolve(request.result);
            request.onerror = () => reject(request.error);
        });
    }

    const queue = {
        all: () => withStore(QUEUE_STORE, 'readonly', (s) => requestToPromise(s.getAll())),
        put: (sale) => withStore(QUEUE_STORE, 'readwrite', (s) => { s.put(sale); }),
        remove: (uuid) => withStore(QUEUE_STORE, 'readwrite', (s) => { s.delete(uuid); }),
    };

    // Pasa las ventas pendientes de la base anterior ("impulso-pos") a ImpulsoPOS_DB.
    // Si la base vieja no existe, se aborta su creación y no queda nada en el equipo.
    function readLegacyQueue() {
        return new Promise((resolve) => {
            let existed = true;
            const request = indexedDB.open(LEGACY_DB_NAME);
            request.onupgradeneeded = (event) => {
                if (event.oldVersion === 0) { existed = false; request.transaction.abort(); }
            };
            request.onerror = () => resolve(null);
            request.onsuccess = () => {
                const db = request.result;
                if (!existed || !db.objectStoreNames.contains(QUEUE_STORE)) { db.close(); resolve([]); return; }
                const getAll = db.transaction(QUEUE_STORE, 'readonly').objectStore(QUEUE_STORE).getAll();
                getAll.onsuccess = () => { db.close(); resolve(getAll.result || []); };
                getAll.onerror = () => { db.close(); resolve(null); };
            };
        });
    }

    const legacyMigration = (async () => {
        try {
            const legacy = await readLegacyQueue();
            if (legacy === null) return;  // no se pudo leer: se conserva para el próximo intento
            if (cfg.secure) {
                const existing = new Set((await queue.all()).map((entry) => entry.client_uuid));
                for (const entry of legacy) {
                    const id = entry.client_uuid || await stableLegacyId(entry);
                    if (!existing.has(id)) {
                        await queue.put({ ...normalizeEntry(entry), client_uuid: id });
                        existing.add(id);
                    }
                }
                return;
            }
            const existing = new Set((await queue.all()).map((entry) => entry.client_uuid));
            for (const entry of legacy) {
                if (!existing.has(entry.client_uuid)) {
                    await queue.put({ ...normalizeEntry(entry), legacySource: true });
                }
            }
            // Retain the source database for recovery and inspection.
        } catch (e) { /* se reintenta en la próxima carga */ }
    })();

    // ---------- Utilidades ----------
    // Aviso en pantalla (sin alert(): traba el lector de códigos y el flujo de cobro)
    function notify(message, tone = 'warning') {
        let box = document.getElementById('pos-offline-notice');
        if (!box) {
            box = document.createElement('div');
            box.id = 'pos-offline-notice';
            box.setAttribute('role', 'status');
            box.setAttribute('aria-live', 'assertive');
            box.style.cssText = 'position:fixed;left:50%;bottom:1rem;transform:translateX(-50%);z-index:2000;'
                + 'max-width:min(560px,calc(100vw - 2rem));box-shadow:0 .5rem 1.5rem rgba(0,0,0,.35);';
            document.body.appendChild(box);
        }
        box.className = `alert alert-${tone} d-flex align-items-start gap-2 mb-0`;
        box.replaceChildren();
        const text = document.createElement('div');
        text.className = 'flex-grow-1';
        text.textContent = message;
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'btn-close';
        close.setAttribute('aria-label', 'Cerrar aviso');
        close.addEventListener('click', () => box.remove());
        box.append(text, close);
        clearTimeout(notify.timer);
        notify.timer = setTimeout(() => box.remove(), tone === 'danger' ? 20000 : 8000);
    }

    function uuidv4() {
        if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        bytes[6] = (bytes[6] & 0x0f) | 0x40;
        bytes[8] = (bytes[8] & 0x3f) | 0x80;
        const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
        return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
    }

    function csrfToken() {
        const input = form.querySelector('input[name="csrfmiddlewaretoken"]');
        return input ? input.value : '';
    }

    // El HTML del POS puede venir de la caché con el token de una sesión anterior (Django lo
    // rota en cada login): se reemplaza por el vigente que entrega el catálogo.
    function setCsrfToken(token) {
        if (!token) return;
        document.querySelectorAll('input[name="csrfmiddlewaretoken"]').forEach((input) => { input.value = token; });
    }

    function currentTotal() {
        const el = document.getElementById('total-amount');
        const value = parseFloat(el ? el.textContent : '');
        return Number.isFinite(value) ? value.toFixed(2) : '0.00';
    }

    // Ventas guardadas por la versión anterior usaban "cart" en lugar de "items"
    function isLegacyPending(entry) {
        return !entry.schema_version && !entry.legacyArchived;
    }

    function normalizeEntry(entry) {
        const { cart, ...rest } = entry;
        return { ...rest, items: entry.items || cart || [] };
    }

    function saleFromForm(formData, clientUuid) {
        let items = [];
        try { items = JSON.parse(formData.get('cart_data') || '[]'); } catch (e) { items = []; }
        const totalAmount = currentTotal();
        const methodId = formData.get('payment_method');
        // SPEC-POS-08: pagos mixtos como array. Con un único medio el servidor cobra el total que
        // calcule (promos incluidas), por eso solo se le envía el método (single_payment).
        let payments = null;
        try { payments = JSON.parse(formData.get('payments_data') || 'null'); } catch (e) { payments = null; }
        const singlePayment = !Array.isArray(payments) || !payments.length;
        const now = new Date().toISOString();
        const stamp = catalogStamp();
        return {
            client_uuid: clientUuid,
            created_at: now,
            // SPEC-35 §3.1: el servidor valoriza con el precio vigente cuando se vendió
            client_created_at: now,
            catalog_synced_at: stamp.at || null,
            catalog_stamp: stamp.stamp || null,
            total_shown: totalAmount,
            items: items.map((item) => ({ ...item, unit_price_shown: Number(item.price).toFixed(2) })),
            payments: singlePayment ? [{ method_id: methodId, amount: totalAmount, reference: '' }] : payments,
            single_payment: singlePayment,
            total_amount: totalAmount,
            customer_id: formData.get('customer_id'),
            payment_method_id: methodId,
            status: formData.get('sale_status') || 'COMPLETED',
            price_list: formData.get('price_list'),
            discount_amount: formData.get('discount_amount') || '0',
            surcharge_amount: formData.get('surcharge_amount') || '0',
            points_redeemed: formData.get('points_redeemed') || '0',
            // SPEC-37: promos elegidas en el cobro (el servidor las valida con la hora de la venta)
            chosen_promos: parseList(formData.get('chosen_promos')),
            coupon_code: formData.get('coupon_code') || '',
            removed_promos: parseList(formData.get('removed_promos')),
        };
    }

    function parseList(value) {
        try { const list = JSON.parse(value || '[]'); return Array.isArray(list) ? list : []; } catch (e) { return []; }
    }

    function syncPayload(entry) {
        const sale = normalizeEntry(entry);
        const { last_error, single_payment, payments, ...rest } = sale;
        return single_payment || !Array.isArray(payments) ? rest : { ...rest, payments: payments };
    }

    // ---------- Semáforo de estado ----------
    function setBadge(el, classes) {
        if (el) el.className = `net-pill ${classes}`;
    }

    async function renderIndicator() {
        let pending = [];
        try { pending = cfg.secure ? await ownEntries() : (await queue.all()).filter(isLegacyPending); } catch (e) { /* IndexedDB no disponible */ }
        const failed = pending.filter((s) => s.last_error);
        const review = cfg.secure ? pending.filter((entry) =>
            ['CONFLICT', 'REJECTED'].includes(entry.queue_state)).length : 0;
        const resolved = cfg.secure ? pending.filter((entry) => entry.queue_state === 'RESOLVED').length : 0;
        const activeCount = pending.length - review - resolved;
        // SPEC-PROD-30 §30.3.1: el servidor no deja cerrar la caja con ventas en la cola de algún equipo
        if (!cfg.secure && window.ImpulsoDevice) window.ImpulsoDevice.report(pending.length);
        const scope = document.getElementById('pos-offline-scope');
        if (cfg.secure && scope) scope.textContent = secureContext
            ? `${secureContext.terminal_name} · ${secureContext.operator_name} · Caja #${secureContext.cash_session_id} · Pendientes: ${activeCount}${review ? ` · En revisión: ${review}` : ''}${resolved ? ` · Tratadas: ${resolved}` : ''}`
            : 'Modo offline pendiente de autorización';

        if (navigator.onLine) {
            setBadge(ui.netBadge, 'is-online');
            if (ui.netText) ui.netText.textContent = 'Conectado';
        } else {
            setBadge(ui.netBadge, 'is-offline');
            if (ui.netText) ui.netText.textContent = 'Modo Sin Conexión (Operando en Local)';
        }

        if (ui.pendingBadge) {
            ui.pendingBadge.classList.toggle('d-none', !pending.length);
            if (ui.pendingText) {
                ui.pendingText.textContent = pending.length === 1
                    ? '1 venta por sincronizar'
                    : `${pending.length} ventas por sincronizar`;
            }
        }
        if (ui.syncButton) {
            ui.syncButton.classList.toggle('d-none', !activeCount);
            ui.syncButton.disabled = syncing || !navigator.onLine;
            ui.syncButton.innerHTML = syncing
                ? '<span class="spinner-border spinner-border-sm me-1"></span>Sincronizando…'
                : '<i class="bi bi-arrow-repeat me-1"></i>Sincronizar ahora';
        }
        if (ui.errorAlert) {
            const messages = [];
            if (syncError && pending.length && navigator.onLine) messages.push(syncError);
            if (failed.length === 1) messages.push(`1 venta no se pudo sincronizar. Error: ${failed[0].last_error}`);
            if (failed.length > 1) messages.push(`${failed.length} ventas no se pudieron sincronizar. Último error: ${failed[0].last_error}`);
            ui.errorAlert.classList.toggle('d-none', !messages.length);
            if (ui.errorText) ui.errorText.textContent = messages.join(' · ');
        }
    }

    // ---------- Catálogo local ----------
    // Actualiza catálogo y token CSRF. Devuelve false si el servidor no respondió.
    async function refreshCatalog() {
        if (!navigator.onLine || !cfg.catalogUrl) return false;
        try {
            const response = await fetch(cfg.catalogUrl, { credentials: 'same-origin', redirect: 'manual', cache: 'no-store' });
            if (!response.ok) return false;
            const data = await response.json();
            setCsrfToken(data.csrf_token);
            // SPEC-35 §3.1: hora (del servidor, firmada) en que se bajó este catálogo
            if (data.catalog_stamp) {
                try { localStorage.setItem(CATALOG_STAMP_KEY, JSON.stringify({ at: data.catalog_synced_at, stamp: data.catalog_stamp })); }
                catch (e) { /* sin storage: el servidor valoriza con la hora de la venta */ }
            }
            // SPEC-33 §5.9: permisos del usuario actual para mostrar u ocultar botones sin conexión
            if (Array.isArray(data.capabilities) && typeof window.posApplyCaps === 'function') window.posApplyCaps(data.capabilities);
            await withStore(CATALOG_STORE, 'readwrite', (s) => {
                s.clear();
                (data.products || []).forEach((p) => s.put(p));
            });
            return true;
        } catch (e) { return false; /* sin conexión: se conserva la copia anterior */ }
    }

    // ---------- Ventas ----------
    async function saveOffline(sale) {
        await queue.put(sale);
        if (typeof window.posResetSale === 'function') window.posResetSale();
        await renderIndicator();
        notify('Sin conexión: la venta se guardó en este equipo y se sincronizará automáticamente al volver internet.');
    }

    async function postSale(formData) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), SALE_TIMEOUT_MS);
        try {
            return await fetch(form.action || cfg.posUrl, {
                method: 'POST',
                body: formData,
                credentials: 'same-origin',
                headers: { 'X-POS-Ajax': '1' },
                signal: controller.signal,
            });
        } finally {
            clearTimeout(timer);
        }
    }

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (submitting) return;

        const clientUuid = uuidv4();
        document.getElementById('client-uuid').value = clientUuid;
        const formData = new FormData(form);
        const sale = saleFromForm(formData, clientUuid);
        if (!sale.items.length) {
            notify('El carrito está vacío.');
            return;
        }

        submitting = true;
        if (cfg.secure) {
            try {
                await handleSecureSale(formData, sale);
            } catch (error) {
                notify('No se pudo guardar ni confirmar la venta. Revisá el indicador de sincronización antes de volver a cobrar.', 'danger');
            } finally {
                submitting = false;
            }
            return;
        }
        try {
            if (!navigator.onLine) {
                await saveOffline(sale);
                return;
            }
            let response = await postSale(formData);
            if (response.status === 403) {
                // Token CSRF vencido (página abierta desde la caché tras un nuevo login):
                // se pide uno vigente y se reintenta una vez con el mismo client_uuid.
                const usedToken = formData.get('csrfmiddlewaretoken');
                if (!(await refreshCatalog())) {
                    await saveOffline(sale);  // sin token nuevo: queda en cola y se sincroniza después
                    return;
                }
                // Si el token que se usó ya era el vigente, el 403 es falta de permisos: no se reintenta
                if (csrfToken() !== usedToken) response = await postSale(new FormData(form));
            }

            const isJson = (response.headers.get('Content-Type') || '').includes('application/json');
            if (isJson && (response.ok || response.status === 400)) {
                // Venta registrada o rechazada con mensaje: recargar para ver el resultado (y el ticket)
                window.location.href = cfg.posUrl;
                return;
            }
            if (response.redirected || response.status >= 500) {
                // Sesión expirada (redirección al login) o servidor caído:
                // se guarda localmente; el client_uuid evita duplicados al sincronizar.
                await saveOffline(sale);
                if (response.redirected) {
                    notify('Tu sesión expiró. Volvé a iniciar sesión para sincronizar las ventas guardadas.', 'danger');
                    window.location.href = response.url;
                }
                return;
            }
            notify(response.status === 403
                ? 'El servidor rechazó la venta (403): su usuario no tiene permiso para vender. Consulte al administrador.'
                : `No se pudo registrar la venta (error ${response.status}). Recargá la página e intentá nuevamente.`, 'danger');
        } catch (error) {
            // Timeout o fallo de red
            await saveOffline(sale);
        } finally {
            submitting = false;
        }
    });

    // ---------- Sincronización ----------
    class SyncHttpError extends Error {
        constructor(response) {
            let message;
            if (response.type === 'opaqueredirect' || response.status === 0) {
                message = 'La sesión expiró: inicie sesión nuevamente para sincronizar las ventas guardadas.';
            } else if (response.status === 403) {
                message = 'El servidor rechazó la sincronización (403). Recargue el POS; si persiste, revise los permisos del usuario.';
            } else {
                message = `Error del servidor al sincronizar (HTTP ${response.status}). Se reintenta automáticamente.`;
            }
            super(message);
        }
    }

    async function syncQueue() {
        if (cfg.secure) return syncSecure();
        if (syncing || !navigator.onLine || !cfg.syncUrl) return;
        await legacyMigration;
        let pending;
        try { pending = (await queue.all()).filter(isLegacyPending); } catch (e) { return; }
        if (!pending.length) { renderIndicator(); return; }

        syncing = true;
        renderIndicator();
        try {
            pending.sort((a, b) => (a.created_at < b.created_at ? -1 : 1));
            for (let start = 0; start < pending.length; start += SYNC_BATCH_SIZE) {
                const batch = pending.slice(start, start + SYNC_BATCH_SIZE);
                let usedToken;
                const send = () => {
                    usedToken = csrfToken();
                    return fetch(cfg.syncUrl, {
                        method: 'POST',
                        credentials: 'same-origin',
                        redirect: 'manual',
                        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': usedToken },
                        body: JSON.stringify({ sales: batch.map(syncPayload) }),
                    });
                };
                let response = await send();
                if (response.status === 403 && (await refreshCatalog()) && csrfToken() !== usedToken) {
                    response = await send();
                }
                if (!response.ok) throw new SyncHttpError(response);
                const data = await response.json();
                const byUuid = Object.fromEntries(batch.map((s) => [s.client_uuid, s]));
                for (const result of data.results || []) {
                    const entry = byUuid[result.client_uuid];
                    if (!entry) continue;
                    if (result.status === 'created' || result.status === 'duplicate') {
                        if (entry.legacySource) await queue.put({ ...entry, legacyArchived: true });
                        else await queue.remove(result.client_uuid);
                    } else {
                        entry.last_error = result.error || 'Error desconocido';
                        await queue.put(entry);
                    }
                }
            }
            syncError = '';
        } catch (error) {
            // Se reintenta en el próximo ciclo; el motivo queda visible en el POS
            syncError = error instanceof SyncHttpError
                ? error.message
                : 'No se pudo contactar al servidor para sincronizar. Se reintenta cada 30 segundos.';
        } finally {
            syncing = false;
            renderIndicator();
        }
    }

    if (ui.syncButton) {
        ui.syncButton.addEventListener('click', () => {
            if (!navigator.onLine) {
                notify('Todavía no hay conexión. Las ventas se sincronizarán solas al volver internet.');
                return;
            }
            syncQueue();
        });
    }

    // ---------- Protocolo versionado ----------
    async function stableLegacyId(entry) {
        const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(entry))));
        bytes[6] = (bytes[6] & 15) | 64;
        bytes[8] = (bytes[8] & 63) | 128;
        const hex = [...bytes.slice(0, 16)].map((byte) => byte.toString(16).padStart(2, '0')).join('');
        return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
    }

    function restoreIdentity() {
        try {
            const stored = JSON.parse(sessionStorage.getItem(contextKey) || 'null');
            if (!stored || (!cfg.shell && stored.operator_id !== cfg.operatorId)) {
                sessionStorage.removeItem(contextKey);
                return;
            }
            secureOwner = stored;
            if (cfg.shell || stored.cash_session_id === cfg.cashId) secureContext = stored;
        } catch (error) { /* Los contextos se pueden volver a emitir con conexión. */ }
    }

    async function postJSON(url, payload) {
        if (!identityActive) throw new Error('La sesión del POS terminó.');
        const response = await fetch(url, {
            method: 'POST', credentials: 'same-origin', cache: 'no-store', redirect: 'manual',
            signal: AbortSignal.timeout(SALE_TIMEOUT_MS),
            headers: {
                'Content-Type': 'application/json', 'X-CSRFToken': csrfToken(),
            },
            body: JSON.stringify(payload),
        });
        if (response.type === 'opaqueredirect' || response.status === 401 || response.status === 403) {
            throw new SyncHttpError(response);
        }
        if (!response.ok) throw new Error('Sin respuesta válida del servidor.');
        return response.json();
    }

    async function refreshSecureContext() {
        if (!identityActive || !navigator.onLine || cfg.shell) return;
        try {
            const next = await postJSON(cfg.contextUrl, {});
            if (!identityActive) return;
            if (next.operator_id !== cfg.operatorId || next.cash_session_id !== cfg.cashId) {
                window.location.replace(cfg.posUrl);
                return;
            }
            secureContext = secureOwner = next;
            sessionStorage.setItem(contextKey, JSON.stringify({
                ...next, csrf_token: undefined,
            }));
            setCsrfToken(next.csrf_token);
            authBlocked = false;
        } catch (error) {
            if (error instanceof SyncHttpError) {
                secureContext = null;
                syncError = error.message;
            }
        }
    }

    async function ownEntries() {
        const owner = secureOwner;
        if (!owner) return [];
        const entries = await withStore(QUEUE_STORE, 'readonly',
            (store) => requestToPromise(store.index('operator_id').getAll(owner.operator_id)));
        return entries.filter((entry) => entry.terminal_id === owner.terminal_id && entry.queue_state !== 'SYNCED');
    }

    function securedSale(sale, origin) {
        return {
            client_uuid: sale.client_uuid, operation_id: sale.client_uuid,
            operation_type: 'SALE', schema_version: 2, queue_state: 'PENDING',
            cash_session_id: origin.cash_session_id, terminal_id: origin.terminal_id,
            operator_id: origin.operator_id, offline_context_id: origin.offline_context_id,
            created_at_client: sale.created_at, client_total: sale.total_amount,
            items: sale.items.map((item) => ({
                id: item.id, qty: String(item.qty), weight: item.weight == null ? null : String(item.weight),
                unit_price_snapshot: Number(item.price).toFixed(2),
            })),
            payments: sale.payments.filter((payment) => payment.method_id).map((payment) => ({
                method_id: payment.method_id, amount: payment.amount,
                reference: String(payment.reference || '').replace(/(?:\d[ -]?){13,}/g, ''),
            })),
            customer_id: sale.customer_id, sale_status: sale.status,
            price_list: sale.price_list, discount_amount: sale.discount_amount,
            surcharge_amount: sale.surcharge_amount, points_redeemed: sale.points_redeemed,
            chosen_promos: (sale.chosen_promos || []).map((p) => ({ id: p.id, proof: String(p.proof || '') })),
            coupon_code: sale.coupon_code || '', removed_promos: sale.removed_promos || [],
        };
    }

    async function handleSecureSale(formData, sale) {
        if (!secureContext || Date.parse(secureContext.expires_at) <= Date.now()) {
            if (navigator.onLine) await refreshSecureContext();
        }
        if (!secureContext || Date.parse(secureContext.expires_at) <= Date.now()) {
            if (!navigator.onLine || cfg.shell) {
                notify('Necesitás una terminal y un turno autorizados con conexión para guardar otra venta.', 'danger');
                return;
            }
            const response = await postSale(formData);
            if (response.redirected || response.ok) window.location.assign(response.redirected ? response.url : cfg.posUrl);
            else {
                const data = await response.json().catch(() => ({}));
                notify(data.error || 'La venta en línea no pudo confirmarse. Verificá la conexión.', 'danger');
            }
            return;
        }

        const operation = securedSale(sale, secureContext);
        const resetSale = () => { if (typeof window.posResetSale === 'function') window.posResetSale(); };
        if (!navigator.onLine) {
            await queue.put(operation);
            resetSale();
            await renderIndicator();
            notify('Sin conexión: la venta se guardó en este equipo y se sincronizará sola al volver internet.');
            return;
        }
        // En línea: el carrito se conserva hasta que el servidor responda. La copia local (estado LIVE,
        // que la sincronización en segundo plano no toma) cubre un corte en medio del envío.
        await queue.put({ ...operation, queue_state: 'LIVE', live_started_at: Date.now() });
        const item = await submitLive(operation);
        if (item?.status === 'SYNCED') {
            await queue.remove(operation.operation_id);
            window.location.assign(cfg.posUrl);
            return;
        }
        if (item?.status === 'REJECTED') {
            // No se guardó nada en el servidor: se corrige el carrito y se vuelve a cobrar
            await queue.remove(operation.operation_id);
            await renderIndicator();
            notify(`La venta no se registró: ${item.detail || item.code}. El carrito se conserva para corregirla.`, 'danger');
            return;
        }
        if (item && ['CONFLICT', 'RESOLVED'].includes(item.status)) {
            await queue.put({ ...operation, queue_state: item.status, last_error: item.code, conflict_id: item.conflict_id });
            resetSale();
            await renderIndicator();
            notify(`La venta quedó en revisión del administrador: ${item.detail || item.code}`, 'danger');
            return;
        }
        // Sin respuesta: queda en la cola con el mismo identificador (el servidor no la duplica)
        const at = retryAt(1);
        await queue.put({
            ...operation, queue_state: 'RETRY_PENDING', retry_count: 1, next_retry_at: at,
            last_error: authBlocked ? syncError : 'Sin confirmación del servidor',
        });
        resetSale();
        scheduleRetry(at);
        await renderIndicator();
        notify('El servidor no confirmó la venta. Quedó guardada en este equipo y se reintenta sola: no la cobres de nuevo.');
    }

    async function submitLive(operation) {
        const { queue_state, retry_count, next_retry_at, last_error, live_started_at, ...payload } = operation;
        try {
            const response = await postJSON(cfg.liveUrl, { operations: [payload] });
            return (response.results || []).find((entry) => entry.operation_id === operation.operation_id) || null;
        } catch (error) {
            if (error instanceof SyncHttpError) {
                authBlocked = true;
                syncError = error.message;
            }
            return null;
        }
    }

    async function announcePending() {
        const context = secureContext;
        if (!context || !navigator.onLine || cfg.shell) return;
        const pending = (await ownEntries()).filter((entry) => entry.cash_session_id === context.cash_session_id
            && ['PENDING', 'SYNCING', 'RETRY_PENDING', 'LIVE'].includes(entry.queue_state)).length;
        if (secureContext !== context) return;
        await postJSON(cfg.heartbeatUrl, { offline_context_id: context.offline_context_id, pending }).catch(() => {});
    }

    function retryAt(attempt) {
        const delay = Math.min(300000, (attempt === 1 ? 5000 : 15000 * 2 ** Math.min(5, attempt - 2)));
        return Date.now() + delay * (0.8 + Math.random() * 0.4);
    }

    function scheduleRetry(at) {
        clearTimeout(retryTimer);
        if (at !== Infinity) retryTimer = setTimeout(syncSecure, Math.max(500, at - Date.now()));
    }

    async function syncSecure() {
        if (syncing || authBlocked || !navigator.onLine || !secureOwner || cfg.shell) return;
        const work = async () => {
            syncing = true;
            let nextRetry = Infinity;
            try {
                await legacyMigration;
                await announcePending();
                const now = Date.now();
                const entries = await ownEntries();
                const conflicts = entries.filter((entry) => entry.queue_state === 'CONFLICT' && entry.conflict_id);
                for (let index = 0; index < conflicts.length; index += SYNC_BATCH_SIZE) {
                    const batch = conflicts.slice(index, index + SYNC_BATCH_SIZE);
                    const ids = batch.map((entry) => entry.conflict_id);
                    const status = await postJSON(cfg.statusUrl, { conflicts: ids }).catch(() => null);
                    if (status) {
                        const resolved = new Set(status.resolved);
                        for (const entry of batch) {
                            if (resolved.has(entry.conflict_id)) {
                                await queue.put({ ...entry, queue_state: 'RESOLVED', last_error: '' });
                            }
                        }
                    }
                }
                const personal = entries.filter((entry) =>
                    !['CONFLICT', 'REJECTED', 'RESOLVED'].includes(entry.queue_state)
                    && (entry.queue_state !== 'LIVE' || now - (entry.live_started_at || 0) > 3 * SALE_TIMEOUT_MS));
                const legacy = (await queue.all()).filter((entry) => !entry.schema_version && !entry.legacyArchived && !entry.legacyRejected);
                const eligible = [...personal, ...legacy].filter((entry) => {
                    if ((entry.next_retry_at || 0) <= now) return true;
                    nextRetry = Math.min(nextRetry, entry.next_retry_at);
                    return false;
                });
                const batches = [];
                for (let index = 0; index < eligible.length; index += SYNC_BATCH_SIZE) {
                    batches.push(eligible.slice(index, index + SYNC_BATCH_SIZE));
                }
                for (const batch of batches) {
                    for (const entry of batch) {
                        if (entry.schema_version === 2) await queue.put({ ...entry, queue_state: 'SYNCING' });
                    }
                    let byId;
                    try {
                        const operations = batch.map((entry) => {
                            if (!entry.schema_version) return { ...entry, schema_version: 1, operation_id: entry.client_uuid };
                            const { queue_state, retry_count, next_retry_at, last_error, live_started_at, ...payload } = entry;
                            return payload;
                        });
                        const response = await postJSON(cfg.syncUrl, { operations });
                        byId = new Map(response.results.map((item) => [item.operation_id, item]));
                    } catch (error) {
                        if (error instanceof SyncHttpError) {
                            authBlocked = true;
                            syncError = error.message;
                        }
                        byId = new Map();
                    }
                    for (const entry of batch) {
                        const item = byId.get(entry.client_uuid);
                        if (item?.status === 'SYNCED') {
                            await queue.remove(entry.client_uuid);
                        } else if (item && ['CONFLICT', 'REJECTED', 'RESOLVED'].includes(item.status)) {
                            await queue.put(entry.schema_version === 2
                                ? { ...entry, queue_state: item.status, last_error: item.code, conflict_id: item.conflict_id }
                                : { ...entry,
                                    legacyArchived: item.code === 'LEGACY_CONTEXT_MISSING' || item.code === 'IDEMPOTENCY_CONFLICT',
                                    legacyRejected: item.status === 'REJECTED',
                                });
                        } else {
                            const count = (entry.retry_count || 0) + 1;
                            const at = retryAt(count);
                            nextRetry = Math.min(nextRetry, at);
                            await queue.put({
                                ...entry, queue_state: 'RETRY_PENDING', retry_count: count, next_retry_at: at,
                                last_error: authBlocked ? syncError : 'Reintento pendiente',
                            });
                        }
                    }
                    if (authBlocked) break;
                }
                await announcePending();
            } finally {
                syncing = false;
                if (!authBlocked) scheduleRetry(nextRetry);
                await renderIndicator();
            }
        };
        if (navigator.locks) {
            return navigator.locks.request('impulso-pos-sync', { ifAvailable: true }, (lock) => lock ? work() : undefined);
        }
        return work();
    }

    // ---------- Service Worker ----------
    async function registerServiceWorker() {
        if (!('serviceWorker' in navigator) || !cfg.swUrl) return;
        try {
            // Las instalaciones previas registraban /pos/sw.js con alcance /pos/: se reemplazan por /sw.js ('/')
            const scopeRoot = new URL('/', window.location.href).href;
            for (const registration of await navigator.serviceWorker.getRegistrations()) {
                if (registration.scope !== scopeRoot) await registration.unregister();
            }
            await navigator.serviceWorker.register(cfg.swUrl, { scope: '/' });
            const registration = await navigator.serviceWorker.ready;
            const assets = [
                ...Array.from(document.querySelectorAll('script[src]'), (el) => el.src),
                ...Array.from(document.querySelectorAll('link[rel="stylesheet"][href]'), (el) => el.href),
            ];
            if (registration.active) {
                registration.active.postMessage({ type: 'CACHE_ASSETS', assets: assets, posUrl: cfg.posUrl });
            }
        } catch (e) { /* el POS sigue funcionando sin Service Worker */ }
    }

    if (cfg.secure) {
        restoreIdentity();
        function clearIdentity() {
            identityActive = false;
            secureContext = secureOwner = null;
        }
        document.addEventListener('submit', (event) => {
            if (event.target.matches('form[data-pos-signout]')) clearIdentity();
        });
        window.addEventListener('online', () => {
            if (cfg.shell) window.location.replace(cfg.posUrl);
            else refreshSecureContext().then(() => syncSecure());
        });
        window.addEventListener('offline', renderIndicator);
        function clearPrivateDisplay() {
            document.getElementById('customer-select')?.replaceChildren(new Option('Consumidor final', ''));
            document.getElementById('balance-alert')?.replaceChildren();
            document.getElementById('form-customer-id').value = '';
        }
        window.addEventListener('pagehide', clearPrivateDisplay);
        window.addEventListener('storage', (event) => {
            if (event.key === 'impulso-offline-identity-epoch') {
                clearIdentity();
                clearPrivateDisplay();
            }
        });
        window.addEventListener('pageshow', (event) => {
            if (event.persisted) window.location.replace(cfg.posUrl);
        });
        registerServiceWorker();
        legacyMigration.then(renderIndicator);
        if (!cfg.shell) {
            refreshSecureContext().then(() => syncSecure());
            setInterval(() => refreshSecureContext().then(() => syncSecure()), SYNC_INTERVAL_MS);
        }
        return;
    }

    // Primero el catálogo (trae el token CSRF vigente), después la sincronización
    window.addEventListener('online', () => { renderIndicator(); refreshCatalog().then(syncQueue); });
    window.addEventListener('offline', renderIndicator);
    setInterval(syncQueue, SYNC_INTERVAL_MS);

    registerServiceWorker();
    legacyMigration.then(renderIndicator);
    refreshCatalog().then(syncQueue);
})();
