/*
 * SPEC-SYNC-05 / SPEC-PWA-11: Service Worker del POS, servido en /sw.js con alcance '/'.
 * - App Shell:
 *   · HTML del POS (/pos/): network-first con tiempo límite y respaldo en caché. El HTML lleva el
 *     token CSRF, la caja abierta y precios vigentes, por eso nunca se sirve viejo si hay red.
 *   · Estilos, scripts (incluido pos-offline.js) y fuentes que pide la pantalla del POS:
 *     stale-while-revalidate. En producción los archivos llevan hash (ManifestStaticFilesStorage);
 *     en desarrollo (DEV_MODE) los propios van network-first para ver los cambios al instante.
 * - Catálogo (/pos/api/catalog/): network-first con respaldo en caché (se actualiza en cada
 *   apertura del POS con conexión).
 * El resto de las páginas del sistema no usan la caché del POS.
 */
const DEV_MODE = false;  // la vista sales.views.service_worker lo pone en true con DEBUG=True
// v12: auditoría 12-11 (SRI en el CDN: las copias opacas "no-cors" de v11 no pasan la verificación)
// v13: SPEC-POS-UI-31 (panel de cobro aparte)
// v14: SPEC-32 (SKU sin distinguir mayúsculas en el POS)
// v15: SEC-006 (offline con terminal y contexto verificados)
// v16: auditoría 27-11 (venta en línea conserva el carrito si se rechaza, avisos sin alert(), CSP con nonce)
// v17: SPEC-33 (permisos por rol: el POS oculta seña, puntos, descuento y fiado según el rol)
// v18: SPEC-35 (la cola offline manda hora, sello del catálogo y precios mostrados)
// v19: SPEC-37 (promociones)
// v20: SPEC-38 (errores del navegador al Centro de diagnóstico, aviso de sincronizar)
const SECURE_OFFLINE = false;  // Configurado en el servidor.
const CACHE_NAME = SECURE_OFFLINE ? 'impulso-pos-v20-secure' : 'impulso-pos-v20';
const SHELL_PATH = '/pos/offline/shell/';
const POS_PATH = '/pos/';
const CATALOG_PATH = `${POS_PATH}api/catalog/`;
const PAGE_NETWORK_TIMEOUT_MS = 4000;

self.addEventListener('install', () => self.skipWaiting());

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys()
            .then((keys) => Promise.all(keys.filter((k) => k.startsWith('impulso-pos-') && k !== CACHE_NAME).map((k) => caches.delete(k))))
            .then(() => self.clients.claim())
    );
});

function isCacheablePage(response) {
    return response && response.ok && !response.redirected && !response.headers.get('X-POS-No-Cache');
}

function offlinePage() {
    return new Response(
        '<h1>Sin conexión</h1><p>Abrí el POS al menos una vez con internet para habilitar el modo sin conexión.</p>',
        { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } }
    );
}

async function networkFirstPage(request) {
    const cache = await caches.open(CACHE_NAME);
    if (SECURE_OFFLINE && !self.navigator.onLine) {
        return (await cache.match(SHELL_PATH)) || offlinePage();
    }
    const network = fetch(request).then(async (response) => {
        if (SECURE_OFFLINE && response.status >= 500) {
            return (await cache.match(SHELL_PATH)) || response;
        }
        if (!SECURE_OFFLINE && isCacheablePage(response)) cache.put(POS_PATH, response.clone());
        return response;
    });
    network.catch(() => { /* se maneja abajo; evita rechazos no capturados si ganó la caché */ });

    // Con internet lento o intermitente no se deja al cajero esperando: tras el tiempo límite
    // se muestra la copia local (la respuesta de red igual actualiza la caché al llegar).
    let timer;
    const timeout = new Promise((resolve) => { timer = setTimeout(resolve, PAGE_NETWORK_TIMEOUT_MS); });
    try {
        const first = await Promise.race([network, timeout]);
        if (first) return first;
        const cached = await cache.match(SECURE_OFFLINE ? SHELL_PATH : POS_PATH);
        return cached || await network;
    } catch (error) {
        return (await cache.match(SECURE_OFFLINE ? SHELL_PATH : POS_PATH)) || offlinePage();
    } finally {
        clearTimeout(timer);
    }
}

async function networkFirst(request) {
    const cache = await caches.open(CACHE_NAME);
    try {
        const response = await fetch(request);
        if (response.ok && !response.redirected) cache.put(request, response.clone());
        return response;
    } catch (error) {
        const cached = await cache.match(request);
        if (cached) return cached;
        throw error;
    }
}

async function staleWhileRevalidate(request) {
    const cache = await caches.open(CACHE_NAME);
    const cached = await cache.match(request);
    const network = fetch(request)
        .then((response) => {
            if (response.ok || response.type === 'opaque') cache.put(request, response.clone());
            return response;
        })
        .catch(() => cached);
    return cached || network;
}

async function isPosClient(clientId) {
    if (!clientId) return false;
    const client = await self.clients.get(clientId);
    return Boolean(client) && new URL(client.url).pathname === POS_PATH;
}

async function posAsset(event, sameOrigin) {
    const request = event.request;
    const fromPos = await isPosClient(event.clientId).catch(() => false);
    if (!fromPos) return fetch(request);  // otras pantallas del sistema: sin caché del POS
    return DEV_MODE && sameOrigin ? networkFirst(request) : staleWhileRevalidate(request);
}

self.addEventListener('fetch', (event) => {
    const request = event.request;
    if (request.method !== 'GET') return;
    const url = new URL(request.url);
    const sameOrigin = url.origin === self.location.origin;

    if (request.mode === 'navigate') {
        if (sameOrigin && url.pathname === POS_PATH) event.respondWith(networkFirstPage(request));
    } else if (!SECURE_OFFLINE && sameOrigin && url.pathname === CATALOG_PATH) {
        event.respondWith(networkFirst(request));
    } else if (['style', 'script', 'font'].includes(request.destination) &&
        (!SECURE_OFFLINE || (sameOrigin ? url.pathname.startsWith('/static/') :
            url.origin === 'https://cdn.jsdelivr.net'))) {
        event.respondWith(posAsset(event, sameOrigin));
    }
});

// La página informa sus recursos para dejarlos disponibles offline desde la primera visita
self.addEventListener('message', (event) => {
    const data = event.data || {};
    if (data.type !== 'CACHE_ASSETS') return;
    if (SECURE_OFFLINE && (!event.source || new URL(event.source.url).pathname !== POS_PATH)) return;
    event.waitUntil((async () => {
        const cache = await caches.open(CACHE_NAME);
        for (const asset of data.assets || []) {
            try {
                if (await cache.match(asset)) continue;
                const location = new URL(asset);
                const sameOrigin = location.origin === self.location.origin;
                if (SECURE_OFFLINE && !(sameOrigin ? location.pathname.startsWith('/static/') :
                    location.origin === 'https://cdn.jsdelivr.net')) continue;
                // CDN con CORS (no "no-cors"): una respuesta opaca no sirve para <link/script integrity crossorigin>
                const response = await fetch(asset, { mode: sameOrigin ? 'same-origin' : 'cors' });
                if (response.ok || response.type === 'opaque') await cache.put(asset, response);
            } catch (e) { /* recurso no disponible */ }
        }
        if (SECURE_OFFLINE) {
            try {
                const shell = await fetch(SHELL_PATH, { credentials: 'same-origin', cache: 'no-store' });
                if (shell.ok && shell.headers.get('X-POS-Redacted-Shell') === '1') {
                    await cache.put(SHELL_PATH, shell);
                }
            } catch (error) { /* El próximo arranque en línea actualiza la copia. */ }
            return;
        }
        // Primera copia de la interfaz del POS (solo si todavía no hay ninguna)
        if (!(await cache.match(SECURE_OFFLINE ? SHELL_PATH : POS_PATH))) {
            try {
                const response = await fetch(data.posUrl || POS_PATH, { credentials: 'same-origin' });
                if (isCacheablePage(response)) await cache.put(POS_PATH, response);
            } catch (e) { /* sin conexión */ }
        }
    })());
});
