(function () {
    'use strict';
    const contextKey = 'impulso-offline-context';
    const epochKey = 'impulso-offline-identity-epoch';

    function forget() {
        try {
            sessionStorage.removeItem(contextKey);
            localStorage.setItem(epochKey, crypto.randomUUID());
        } catch (error) { /* El servidor mantiene la autoridad de sesión. */ }
    }

    document.addEventListener('submit', (event) => {
        if (event.target.matches('form[data-pos-signout], form[data-pos-signin]')) forget();
    });
    window.addEventListener('storage', (event) => {
        if (event.key !== epochKey) return;
        sessionStorage.removeItem(contextKey);
        if (window.POS_OFFLINE_CONFIG?.secure) window.location.replace('/login/');
    });
})();
