/*
 * SPEC-38: "Copiar reporte técnico" en el Centro de diagnóstico (sin atributos onclick: CSP).
 */
(function () {
    'use strict';

    async function copy(text) {
        if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(text);
            return;
        }
        const area = document.createElement('textarea');
        area.value = text;
        area.style.cssText = 'position:fixed;opacity:0;';
        document.body.appendChild(area);
        area.select();
        document.execCommand('copy');
        area.remove();
    }

    document.addEventListener('click', async (event) => {
        const button = event.target.closest('[data-copy-target]');
        if (!button) return;
        const source = document.getElementById(button.dataset.copyTarget);
        if (!source) return;
        const original = button.innerHTML;
        try {
            await copy(source.value);
            button.textContent = '✔ Reporte copiado: pegalo en el issue o en el agente';
        } catch (error) {
            source.classList.remove('visually-hidden');
            source.removeAttribute('aria-hidden');
            source.select();
            button.textContent = 'No se pudo copiar: seleccioná el texto y copialo a mano';
        }
        setTimeout(() => { button.innerHTML = original; }, 4000);
    });
})();
