/*
 * SPEC-UX-18: utilidades de interfaz compartidas.
 * - Tablas exportables: <button data-export-csv="#tabla" data-filename="x.csv">. Las celdas con
 *   data-export="skip" (acciones) no se exportan; data-value="1234.5" exporta el número crudo.
 * - ImpulsoCharts: colores de Chart.js leídos del tema actual (claro/oscuro) y del acento.
 */
(function () {
    'use strict';

    // ---------- CSV ----------
    function cellText(cell) {
        if (cell.dataset.value !== undefined) return cell.dataset.value;
        return cell.innerText.replace(/\s+/g, ' ').trim();
    }

    function tableToCsv(table) {
        const skip = new Set();
        const headRow = table.tHead && table.tHead.rows[0];
        if (headRow) Array.from(headRow.cells).forEach((c, i) => { if (c.dataset.export === 'skip') skip.add(i); });
        const rows = [];
        Array.from(table.rows).forEach((row) => {
            if (row.querySelector('td[colspan]') && row.cells.length === 1) return;  // fila "sin datos"
            const cells = Array.from(row.cells).filter((c, i) => !skip.has(i) && c.dataset.export !== 'skip');
            rows.push(cells.map((c) => `"${cellText(c).replace(/"/g, '""')}"`).join(';'));
        });
        // BOM + ';' para que Excel en español lo abra con columnas y tildes correctas
        return '﻿' + rows.join('\r\n');
    }

    document.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-export-csv]');
        if (!btn) return;
        const table = document.querySelector(btn.dataset.exportCsv);
        if (!table) return;
        const blob = new Blob([tableToCsv(table)], { type: 'text/csv;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = btn.dataset.filename || 'reporte.csv';
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
    });

    // ---------- Gráficos ----------
    function css(name) {
        return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    }

    const charts = [];

    window.ImpulsoCharts = {
        theme() {
            return {
                accent: css('--accent') || '#0ea5e9',
                ok: css('--ok') || '#10b981',
                warn: css('--warn') || '#f59e0b',
                danger: css('--danger') || '#ef4444',
                text: css('--muted') || '#94a3b8',
                grid: css('--line') || '#334155',
                surface: css('--surface') || '#1e293b',
            };
        },
        // Serie categórica: el acento y luego tonos que se distinguen entre sí en ambos temas
        palette(n) {
            const t = this.theme();
            const base = [t.accent, '#8b5cf6', t.ok, t.warn, '#ec4899', '#14b8a6', '#f97316', '#6366f1', '#84cc16', t.danger];
            return Array.from({ length: n }, (_, i) => base[i % base.length]);
        },
        alpha(hex, a) {
            const m = /^#([0-9a-f]{6})$/i.exec(hex);
            if (!m) return hex;
            const v = parseInt(m[1], 16);
            return `rgba(${(v >> 16) & 255}, ${(v >> 8) & 255}, ${v & 255}, ${a})`;
        },
        applyDefaults() {
            if (!window.Chart) return;
            const t = this.theme();
            Chart.defaults.color = t.text;
            Chart.defaults.borderColor = t.grid;
            Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
            Chart.defaults.plugins.tooltip.backgroundColor = '#0b1222';
            Chart.defaults.plugins.tooltip.padding = 10;
            Chart.defaults.plugins.tooltip.cornerRadius = 8;
        },
        // build(): devuelve la config; se vuelve a llamar al cambiar el tema
        create(canvas, build) {
            if (!window.Chart || !canvas) return null;
            this.applyDefaults();
            const entry = { canvas, build, chart: new Chart(canvas, build(this.theme())) };
            charts.push(entry);
            return entry.chart;
        },
    };

    document.addEventListener('impulso:theme', () => {
        if (!window.Chart || !charts.length) return;
        // Se espera un frame para que las variables CSS del nuevo tema estén aplicadas
        requestAnimationFrame(() => {
            window.ImpulsoCharts.applyDefaults();
            charts.forEach((entry) => {
                entry.chart.destroy();
                entry.chart = new Chart(entry.canvas, entry.build(window.ImpulsoCharts.theme()));
            });
        });
    });
})();
