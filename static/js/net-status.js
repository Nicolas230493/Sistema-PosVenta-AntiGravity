/*
 * SPEC-UX-18 Etapa 1: semáforo de red en todas las pantallas.
 * En el POS lo maneja pos-offline.js (que además sincroniza); acá solo se informa:
 * conexión y cantidad de ventas guardadas en este equipo (IndexedDB) esperando sincronizar.
 */
(function () {
    'use strict';
    if (window.POS_OFFLINE_CONFIG) return;  // pantalla del POS

    const DB_NAME = 'ImpulsoPOS_DB';
    const QUEUE_STORE = 'offline_sales_queue';
    const badge = document.getElementById('pos-net-badge');
    const text = document.getElementById('pos-net-text');
    const pending = document.getElementById('pos-pending-badge');
    const pendingText = document.getElementById('pos-pending-text');
    if (!badge) return;

    // Abre la base solo si ya existe: si se creara vacía acá, pos-offline.js no podría crear sus stores.
    function countPending() {
        return new Promise((resolve) => {
            if (!('indexedDB' in window)) { resolve(0); return; }
            let request;
            try { request = indexedDB.open(DB_NAME); } catch (e) { resolve(0); return; }
            request.onupgradeneeded = () => request.transaction.abort();
            request.onerror = () => resolve(0);
            request.onsuccess = () => {
                const db = request.result;
                if (!db.objectStoreNames.contains(QUEUE_STORE)) { db.close(); resolve(0); return; }
                const count = db.transaction(QUEUE_STORE, 'readonly').objectStore(QUEUE_STORE).count();
                count.onsuccess = () => { db.close(); resolve(count.result); };
                count.onerror = () => { db.close(); resolve(0); };
            };
        });
    }

    async function render() {
        const online = navigator.onLine;
        badge.className = `net-pill ${online ? 'is-online' : 'is-offline'}`;
        if (text) text.textContent = online ? 'Conectado' : 'Sin conexión';
        const count = await countPending();
        if (pending) {
            pending.classList.toggle('d-none', !count);
            if (pendingText) pendingText.textContent = count === 1 ? '1 venta por sincronizar' : `${count} ventas por sincronizar`;
            pending.title = 'Abrí el POS con conexión para enviarlas al servidor';
        }
    }

    window.addEventListener('online', render);
    window.addEventListener('offline', render);
    render();
})();
