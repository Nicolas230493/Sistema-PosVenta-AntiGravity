/*
 * SPEC-UX-18 Etapa 1: semáforo de red en todas las pantallas.
 * En el POS lo maneja pos-offline.js (que además sincroniza); acá solo se informa:
 * conexión y cantidad de ventas guardadas en este equipo (IndexedDB) esperando sincronizar.
 */
(function () {
    'use strict';

    const DB_NAME = 'ImpulsoPOS_DB';
    const QUEUE_STORE = 'offline_sales_queue';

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
                const store = db.transaction(QUEUE_STORE, 'readonly').objectStore(QUEUE_STORE);
                const secure = window.IMPULSO_SECURE_OFFLINE;
                let owner = null;
                try { owner = JSON.parse(sessionStorage.getItem('impulso-offline-context') || 'null'); } catch (e) { /* sin contexto */ }
                if (secure && (!owner || secure.operator !== owner.operator_id || !store.indexNames.contains('operator_id'))) {
                    db.close(); resolve(0); return;
                }
                const count = secure ? store.index('operator_id').getAll(owner.operator_id) : store.getAll();
                count.onsuccess = () => {
                    db.close();
                    const pending = count.result.filter((entry) => secure
                        ? entry.terminal_id === owner.terminal_id && entry.cash_session_id === owner.cash_session_id
                            && ['PENDING', 'SYNCING', 'RETRY_PENDING'].includes(entry.queue_state)
                        : !entry.schema_version && !entry.legacyArchived);
                    resolve(pending.length);
                };
                count.onerror = () => { db.close(); resolve(0); };
            };
        });
    }

    // SPEC-PROD-30 §30.3.1: la pantalla de cierre de caja lo usa para revisar la cola de este equipo
    window.ImpulsoOffline = { countPending };
    if (window.POS_OFFLINE_CONFIG) return;  // pantalla del POS: el semáforo lo maneja pos-offline.js

    const badge = document.getElementById('pos-net-badge');
    const text = document.getElementById('pos-net-text');
    const pending = document.getElementById('pos-pending-badge');
    const pendingText = document.getElementById('pos-pending-text');
    if (!badge) return;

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
        if (window.ImpulsoDevice) window.ImpulsoDevice.report(count);
    }

    window.addEventListener('online', render);
    window.addEventListener('offline', render);
    setInterval(render, 60000);
    render();
})();
