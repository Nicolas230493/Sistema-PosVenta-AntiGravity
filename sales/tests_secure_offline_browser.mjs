import { spawn } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';

const { url, terminal, operatorSession, alternateSession, returningSession } = JSON.parse(
    await new Promise((resolve) => {
        let input = '';
        process.stdin.on('data', (part) => { input += part; });
        process.stdin.on('end', () => resolve(input));
    }),
);
const profile = await mkdtemp(join(tmpdir(), 'impulso-offline-browser-'));
const chrome = spawn(process.env.POS_BROWSER_BINARY || 'google-chrome', [
    '--headless', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    '--no-first-run', '--disable-background-networking', '--ignore-certificate-errors',
    '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank',
], { stdio: ['ignore', 'ignore', 'pipe'] });
let socket;

try {
    const browserEndpoint = await new Promise((resolve, reject) => {
        const timeout = setTimeout(() => reject(new Error('Chrome no inició')), 12000);
        chrome.stderr.on('data', (chunk) => {
            const match = String(chunk).match(/DevTools listening on (ws:\/\/[^/]+)/);
            if (match) {
                clearTimeout(timeout);
                resolve(match[1].replace('ws:', 'http:'));
            }
        });
        chrome.on('error', reject);
    });
    const pages = await fetch(`${browserEndpoint}/json/list`).then((response) => response.json());
    socket = new WebSocket(pages.find((page) => page.type === 'page').webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
        socket.addEventListener('open', resolve, { once: true });
        socket.addEventListener('error', reject, { once: true });
    });

    const pending = new Map();
    const localResponses = [];
    let nextId = 0;
    socket.addEventListener('message', ({ data }) => {
        const event = JSON.parse(data);
        if (event.method === 'Network.responseReceived' && event.params.response.url.startsWith(`${url}/`)) {
            const { status, url: responseUrl } = event.params.response;
            localResponses.push(`${status} ${new URL(responseUrl).pathname}`);
        }
        const request = pending.get(event.id);
        if (!request) return;
        pending.delete(event.id);
        if (event.error) request.reject(new Error(event.error.message));
        else request.resolve(event.result);
    });

    function cdp(method, params = {}, sessionId) {
        return new Promise((resolve, reject) => {
            const id = ++nextId;
            pending.set(id, { resolve, reject });
            socket.send(JSON.stringify({ id, method, params, sessionId }));
        });
    }

    async function evaluate(expression) {
        const response = await cdp('Runtime.evaluate', {
            expression, returnByValue: true, awaitPromise: true,
        });
        if (response.exceptionDetails) {
            throw new Error(response.exceptionDetails.exception?.description || response.exceptionDetails.text);
        }
        return response.result.value;
    }

    async function until(label, expression) {
        let lastError;
        for (let attempt = 0; attempt < 100; attempt++) {
            try {
                if (await evaluate(expression)) return;
            } catch (error) { lastError = error; }
            await wait(150);
        }
        throw new Error(`${label} ${lastError || ''}`);
    }

    let workerSession;
    async function setOffline(offline) {
        const conditions = { offline, latency: 0, downloadThroughput: -1, uploadThroughput: -1 };
        if (workerSession) await cdp('Network.emulateNetworkConditions', conditions, workerSession);
        await cdp('Network.emulateNetworkConditions', conditions);
    }

    const queueCount = `new Promise((resolve, reject) => {
        const request = indexedDB.open('ImpulsoPOS_DB');
        request.onerror = reject;
        request.onsuccess = () => {
            const db = request.result;
            const count = db.transaction('offline_sales_queue').objectStore('offline_sales_queue').count();
            count.onsuccess = () => { db.close(); resolve(count.result); };
        };
    })`;
    const hasContext = "Boolean(sessionStorage.getItem('impulso-offline-context'))";
    const sessionCookie = (value) => cdp('Network.setCookie', { url, name: 'sessionid', value, httpOnly: true });
    await cdp('Page.enable');
    await cdp('Network.enable');
    await sessionCookie(operatorSession);
    await cdp('Network.setCookie', { url, name: 'impulso_pos_terminal', value: terminal, httpOnly: true });
    await cdp('Page.navigate', { url: `${url}/pos/` });
    try {
        await until('Contexto inicial ausente', hasContext);
    } catch (error) {
        const diagnostics = await evaluate("JSON.stringify({ path: location.pathname, ready: document.readyState, config: Boolean(window.POS_OFFLINE_CONFIG) })");
        throw new Error(`${error.message} ${diagnostics}\n${localResponses.join('\n')}`);
    }
    await until('No se guardó la pantalla offline', "caches.match('/pos/offline/shell/').then(Boolean)");
    await until('Service Worker sin control', 'Boolean(navigator.serviceWorker.controller)');
    const { targetInfos } = await cdp('Target.getTargets');
    const worker = targetInfos.find((target) => target.type === 'service_worker' && target.url === `${url}/sw.js`);
    if (worker) {
        ({ sessionId: workerSession } = await cdp('Target.attachToTarget', { targetId: worker.targetId, flatten: true }));
        await cdp('Network.enable', {}, workerSession);
    }
    await setOffline(true);
    await evaluate(`window.alert = () => {};
        document.querySelector('.add-to-cart').click();
        document.querySelector('.pay-btn').click();
        document.getElementById('pos-form').dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    `);
    await until('La venta no quedó persistida', `(${queueCount}).then((count) => count === 1)`);
    await cdp('Page.navigate', { url: `${url}/pos/` });
    try {
        await until('No abrió el POS offline', 'window.POS_OFFLINE_CONFIG?.shell === true');
    } catch (error) {
        const diagnostics = await evaluate("JSON.stringify({ url: location.href, title: document.title, online: navigator.onLine, shell: window.POS_OFFLINE_CONFIG?.shell })");
        throw new Error(`${error.message} ${diagnostics}`);
    }
    if (await evaluate("document.body.textContent.includes('Cliente reservado E2E')")) {
        throw new Error('Se almacenaron datos privados en la pantalla offline');
    }

    await cdp('Network.setBlockedURLs', { urls: ['*/api/pos/offline/sync/'] });
    await setOffline(false);
    await until('El POS no volvió en línea', 'window.POS_OFFLINE_CONFIG?.shell === false && navigator.onLine');
    await until('Sesión previa sin contexto', hasContext);
    // Retener una respuesta válida hasta que empiece el cierre de sesión.
    await evaluate(`(() => {
        const originalFetch = window.fetch;
        window.fetch = async (resource, ...args) => {
            const response = await originalFetch(resource, ...args);
            if (resource === window.POS_OFFLINE_CONFIG.contextUrl && response.ok) {
                const context = await response.json();
                response.json = () => new Promise((resolve) => {
                    window.releaseOfflineContext = () => resolve(context);
                });
            }
            return response;
        };
        window.dispatchEvent(new Event('online'));
    })()`);
    await until('No se pudo retener el contexto', 'typeof window.releaseOfflineContext === "function"');
    const contextRestored = await evaluate(`(async () => {
        const form = document.querySelector('form[data-pos-signout]');
        form.addEventListener('submit', (event) => event.preventDefault(), { once: true });
        form.requestSubmit();
        window.releaseOfflineContext();
        await new Promise((resolve) => setTimeout(resolve, 0));
        return ${hasContext};
    })()`);
    if (contextRestored) throw new Error('Una respuesta tardía restauró el contexto tras el cierre de sesión');
    await evaluate("document.querySelector('form[data-pos-signout]').requestSubmit()");
    try {
        await until('No terminó el cierre de sesión', "location.pathname === '/login/' && !sessionStorage.getItem('impulso-offline-context')");
    } catch (error) {
        const diagnostics = await evaluate("JSON.stringify({ path: location.pathname, title: document.title, online: navigator.onLine, body: document.body.textContent.slice(0, 100).trim() })");
        throw new Error(`${error.message} ${diagnostics}`);
    }
    if (await evaluate(queueCount) !== 1) throw new Error('Cerrar sesión perdió la venta');
    await cdp('Network.setBlockedURLs', { urls: [] });
    await sessionCookie(alternateSession);
    await cdp('Page.navigate', { url: `${url}/pos/` });
    await until('No inició el operador suplente', `window.POS_OFFLINE_CONFIG?.shell === false &&
        document.getElementById('pos-offline-scope')?.textContent.includes('suplente')`);
    if (!await evaluate("document.getElementById('pos-offline-scope').textContent.includes('Pendientes: 0')")) {
        throw new Error('El operador suplente vio pendientes ajenos');
    }
    if (await evaluate(queueCount) !== 1) throw new Error('El cambio de operador perdió la venta');
    await evaluate(`(async () => {
        const registration = await navigator.serviceWorker.getRegistration();
        await registration.unregister();
        await navigator.serviceWorker.register('/sw.js', { scope: '/' });
    })()`);
    if (await evaluate(queueCount) !== 1) throw new Error('La reinstalación del Service Worker perdió la venta');
    await sessionCookie(returningSession);
    await cdp('Page.navigate', { url: `${url}/pos/` });
    await until('No se confirmó la venta al regresar el operador original', `(${queueCount}).then((count) => count === 0)`);
} finally {
    socket?.close();
    chrome.kill('SIGTERM');
    if (chrome.exitCode === null && chrome.signalCode === null) {
        await new Promise((resolve) => chrome.once('exit', resolve));
    }
    await rm(profile, { recursive: true, force: true, maxRetries: 3 });
}
