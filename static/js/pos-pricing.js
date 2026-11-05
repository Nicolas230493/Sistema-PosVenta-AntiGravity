/*
 * Precio de cada renglón del POS con las promociones vigentes.
 * Es la misma cuenta que sales/services.py (price_line): el total que ve el cajero tiene que ser,
 * al centavo, el que registra el servidor. Si se cambia una, se cambia la otra
 * (sales/tests_pricing_parity.py las compara).
 *
 * Los importes se calculan con enteros (BigInt) en lugar de números con coma flotante, y se
 * redondea "mitad para arriba" a centavos, igual que Decimal ROUND_HALF_UP en Python.
 */
(function (root) {
    'use strict';

    const SCALE = 12;                       // decimales internos
    const ONE = 10n ** BigInt(SCALE);
    const CENT = 10n ** BigInt(SCALE - 2);  // un centavo en la escala interna

    /** "1599.99", 1599.99 o "1599,99" → BigInt en la escala interna. */
    function toFixed(value) {
        let s = String(value ?? '').trim().replace(',', '.');
        if (!s || !/^-?\d*(\.\d*)?(e[-+]?\d+)?$/i.test(s)) return 0n;
        if (/e/i.test(s)) s = Number(s).toFixed(SCALE);
        const negative = s.startsWith('-');
        if (negative) s = s.slice(1);
        const [int = '0', frac = ''] = s.split('.');
        const digits = BigInt((int || '0') + frac.slice(0, SCALE).padEnd(SCALE, '0'));
        return negative ? -digits : digits;
    }

    /** a / b redondeado mitad para arriba (enteros). */
    function divRound(a, b) {
        if (b < 0n) { a = -a; b = -b; }
        const q = a / b;
        const r = a % b;
        if (r === 0n) return q;
        if (a >= 0n) return (2n * r >= b) ? q + 1n : q;
        return (-2n * r >= b) ? q - 1n : q;
    }

    /** Redondea a centavos y devuelve centavos (BigInt). */
    function toCents(fixed) {
        return divRound(fixed, CENT);
    }

    const centsToNumber = (cents) => Number(cents) / 100;

    /** Fecha local del equipo: { iso: 'AAAA-MM-DD', weekday: 0 = lunes … 6 = domingo } */
    function localToday(date) {
        const d = date || new Date();
        const pad = (n) => String(n).padStart(2, '0');
        return {
            iso: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
            weekday: (d.getDay() + 6) % 7,
        };
    }

    function isTarget(promo, productId, categoryId) {
        if ((promo.product_ids || []).includes(productId)) return true;
        return categoryId != null && (promo.category_ids || []).includes(categoryId);
    }

    function isCurrent(promo, today) {
        if (promo.start && today.iso < promo.start) return false;
        if (promo.end && today.iso > promo.end) return false;
        return true;
    }

    /**
     * line: { productId, categoryId, price, qty }  (price por unidad o por kg/l/m; qty con hasta 3 decimales)
     * Devuelve { unitCents, subtotalCents, savingsCents, labels } con BigInt en centavos.
     */
    function priceLine(line, promotions, today) {
        today = today || localToday();
        const productId = Number(line.productId);
        const categoryId = line.categoryId == null || line.categoryId === '' ? null : Number(line.categoryId);
        const listPrice = toFixed(line.price);
        const qty = divRound(toFixed(line.qty), 10n ** BigInt(SCALE - 3)) * 10n ** BigInt(SCALE - 3);
        let price = listPrice;
        let pack = null;
        const labels = [];

        (promotions || []).forEach((promo) => {
            if (!isCurrent(promo, today) || !isTarget(promo, productId, categoryId)) return;
            const percent = divRound(toFixed(promo.discount), 10n ** BigInt(SCALE - 2));  // centésimas de %
            if (promo.type === 'PERCENT' || (promo.type === 'DAY_DISCOUNT' && promo.day != null && Number(promo.day) === today.weekday)) {
                price -= (price * percent) / 10000n;
                labels.push(`-${Number(percent) / 100}%`);
            } else if (promo.type === 'FIXED_QTY') {
                const size = BigInt(Math.trunc(Number(promo.fixed_qty) || 0));
                if (size > 0n && qty >= size * ONE) {
                    const packs = qty / (size * ONE);
                    pack = { packs, rest: qty - packs * size * ONE, price: toFixed(promo.fixed_price) };
                    labels.push(promo.name || `${size}x`);
                }
            }
        });

        let unitCents;
        let subtotalCents;
        if (pack && qty > 0n) {
            const exact = pack.packs * pack.price + (pack.rest * price) / ONE;
            subtotalCents = toCents(exact);
            unitCents = divRound(subtotalCents * ONE, qty);
        } else {
            unitCents = toCents(price);
            subtotalCents = toCents((unitCents * CENT * qty) / ONE);
        }
        const fullCents = toCents((listPrice * qty) / ONE);
        return { unitCents, subtotalCents, savingsCents: fullCents - subtotalCents, labels };
    }

    const api = { priceLine, localToday, toFixed, toCents, divRound, centsToNumber };
    if (typeof module === 'object' && module.exports) module.exports = api;
    else root.ImpulsoPricing = api;
})(typeof window !== 'undefined' ? window : globalThis);
