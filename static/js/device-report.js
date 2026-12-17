/*
 * SPEC-PROD-30 §30.3.1: cada equipo le avisa al servidor cuántas ventas offline tiene sin sincronizar,
 * para que no se pueda cerrar la caja mientras haya ventas de ese turno guardadas en algún equipo.
 *
 * window.ImpulsoDevice.report(cantidad): lo llaman pos-offline.js (en el POS) y net-status.js (en el
 * resto de las pantallas) cada vez que cuentan la cola. Se envía cuando la cantidad cambia o cada 60 s.
 *
 * Límite conocido: un equipo SIN conexión no puede avisar. Si guardó ventas después de su último
 * aviso, el servidor no lo sabe hasta que vuelva la conexión (la pantalla de cierre del propio equipo
 * igual lee su cola local y bloquea el botón).
 */
(function () {
    'use strict';

    const ID_KEY = 'impulso-device-id';
    const MIN_INTERVAL_MS = 60000;
    let lastSent = { count: null, at: 0 };

    function deviceId() {
        try {
            let id = localStorage.getItem(ID_KEY);
            if (!id) {
                id = (window.crypto && crypto.randomUUID) ? crypto.randomUUID()
                    : 'd-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
                localStorage.setItem(ID_KEY, id);
            }
            return id;
        } catch (e) {
            // Sin almacenamiento cada carga sería un equipo "nuevo" con ventas viejas: mejor no informar
            return null;
        }
    }

    function csrfToken() {
        const input = document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (input && input.value) return input.value;
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.content : '';
    }

    function label() {
        const ua = navigator.userAgent || '';
        const os = /Android/i.test(ua) ? 'Android' : /iPhone|iPad/i.test(ua) ? 'iOS' : /Windows/i.test(ua) ? 'Windows'
            : /Mac OS/i.test(ua) ? 'Mac' : /Linux/i.test(ua) ? 'Linux' : 'Equipo';
        const browser = /Edg\//.test(ua) ? 'Edge' : /Chrome\//.test(ua) ? 'Chrome' : /Firefox\//.test(ua) ? 'Firefox'
            : /Safari\//.test(ua) ? 'Safari' : 'Navegador';
        return `${os} · ${browser}`;
    }

    function report(count) {
        const url = window.IMPULSO_DEVICE_REPORT_URL;
        const id = deviceId();
        if (!url || !id || !navigator.onLine) return;
        const now = Date.now();
        if (count === lastSent.count && now - lastSent.at < MIN_INTERVAL_MS) return;
        lastSent = { count, at: now };
        fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            keepalive: true,
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
            body: JSON.stringify({ device_id: id, pending: count, label: label() }),
        }).then((response) => (response.ok ? response.json() : null))
            .then((data) => { if (data && data.sync_reminder) showReminder(count); })
            .catch(() => { lastSent.at = 0; /* se reintenta en el próximo conteo */ });
    }

    // SPEC-38: el Dueño pidió desde el Centro de diagnóstico que este equipo sincronice
    function showReminder(count) {
        if (document.getElementById('impulso-sync-reminder')) return;
        const box = document.createElement('div');
        box.id = 'impulso-sync-reminder';
        box.setAttribute('role', 'alert');
        box.className = 'alert alert-warning d-flex align-items-start gap-2 mb-0';
        box.style.cssText = 'position:fixed;left:50%;top:1rem;transform:translateX(-50%);z-index:2100;'
            + 'max-width:min(560px,calc(100vw - 2rem));box-shadow:0 .5rem 1.5rem rgba(0,0,0,.35);';
        const text = document.createElement('div');
        text.className = 'flex-grow-1';
        text.textContent = `Este equipo tiene ${count} venta${count === 1 ? '' : 's'} sin sincronizar. `
            + 'Conectate a internet y abrí el POS para que se envíen.';
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'btn-close';
        close.setAttribute('aria-label', 'Cerrar aviso');
        close.addEventListener('click', () => box.remove());
        box.append(text, close);
        document.body.appendChild(box);
    }

    window.ImpulsoDevice = { report, deviceId };
})();
