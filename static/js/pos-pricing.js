/*
 * Precio de la venta del POS con las promociones vigentes (SPEC-37: priceSale).
 * Es la misma cuenta que sales/promotions/engine.py (price_sale): el total que ve el cajero tiene que ser,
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

    /** Fecha y hora local del equipo: { iso, weekday: 0 = lunes … 6 = domingo, time: 'HH:MM:SS' } */
    function localNow(date) {
        const d = date || new Date();
        const pad = (n) => String(n).padStart(2, '0');
        return { ...localToday(d), time: `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` };
    }

    // ------------------------------------------------------------------ SPEC-37: motor de promociones
    // Copia de sales/promotions/engine.py (mismo orden, mismos redondeos). Importes en la escala
    // interna (BigInt, 12 decimales); centavos donde el servidor trabaja con centavos.
    const PERCENT_TYPES = ['PERCENT', 'DAY_DISCOUNT', 'HAPPY_HOUR', 'GROUP', 'COUPON'];
    const PACK_TYPES = ['FIXED_QTY', 'NXM', 'SECOND_UNIT'];
    const LINE_TYPES = ['SPECIAL_PRICE', ...PACK_TYPES, ...PERCENT_TYPES];
    const REASONS = {
        notCurrent: 'no está vigente en este momento',
        payment: 'se quitó: no se está pagando con el medio de la promo',
        proof: 'falta el dato de respaldo',
        notApplicable: 'no aplica a esta venta',
    };
    const cents = (fixed) => toCents(fixed);                 // escala interna → centavos (mitad para arriba)
    const fromCents = (c) => BigInt(c) * CENT;               // centavos → escala interna
    const money = (fixed) => fromCents(toCents(fixed));      // redondea a centavos, en la escala interna
    const pctOf = (promo) => divRound(toFixed(promo.discount), 10n ** BigInt(SCALE - 2));   // centésimas de %

    function targets(promo, line) {
        if ((promo.excluded_ids || []).includes(line.productId)) return false;
        if (promo.all || (promo.product_ids || []).includes(line.productId)) return true;
        return line.categoryId != null && (promo.category_ids || []).includes(line.categoryId);
    }

    function isCurrent(promo, now) {
        if (promo.start && now.iso < promo.start) return false;
        if (promo.end && now.iso > promo.end) return false;
        if ((promo.weekdays || []).length && !promo.weekdays.map(Number).includes(now.weekday)) return false;
        if (promo.type === 'DAY_DISCOUNT' && (promo.day == null || Number(promo.day) !== now.weekday)) return false;
        if (promo.start_time && promo.end_time) {
            const t = now.time || '12:00:00';
            if (!(promo.start_time <= t && t < promo.end_time)) return false;
        }
        return true;
    }

    /** Reparte `amountCents` según `weights` (centavos), igual que split_cents. */
    function splitCents(amountCents, weights) {
        const total = weights.reduce((a, w) => a + (w > 0n ? w : 0n), 0n);
        const shares = weights.map(() => 0n);
        if (total <= 0n || amountCents === 0n) return shares;
        let last = -1;
        weights.forEach((w, i) => { if (w > 0n) last = i; });
        let remaining = amountCents;
        weights.forEach((w, i) => {
            if (w <= 0n) return;
            if (i === last) { shares[i] = remaining; return; }
            const share = divRound(amountCents * w, total);
            shares[i] = share;
            remaining -= share;
        });
        return shares;
    }

    function methodsOf(ctx) { return new Set((ctx.payments || []).map((p) => String(p[0]))); }

    function status(promo, ctx) {
        const chosen = ctx.chosen || {};
        const coupons = ctx.coupons || [];
        const picked = promo.type === 'COUPON' ? coupons.includes(promo.coupon) : Object.prototype.hasOwnProperty.call(chosen, String(promo.id));
        if (promo.type === 'COUPON' || promo.mode === 'CHOOSE') {
            if (!picked) return [false, null];
        } else if ((ctx.removed || []).map(Number).includes(promo.id)) {
            return [false, null];
        }
        let reason = null;
        if (!isCurrent(promo, ctx.now)) reason = REASONS.notCurrent;
        else if (promo.type === 'PAYMENT_METHOD' && !methodsOf(ctx).has(String(promo.method_id))) reason = REASONS.payment;
        else if (promo.only_group && String(promo.group || '').trim().toLowerCase() !== String(ctx.customerGroup || '').trim().toLowerCase()) reason = `es solo para clientes del grupo ${promo.group}`;
        else if (promo.requires_proof && promo.mode === 'CHOOSE' && !String(chosen[String(promo.id)] || '').trim()) reason = REASONS.proof;
        if (reason) return [false, picked ? reason : null];
        return [true, null];
    }

    function packFor(promo, unit) {
        if (promo.type === 'FIXED_QTY') return [BigInt(Math.trunc(Number(promo.fixed_qty) || 0)), toFixed(promo.fixed_price)];
        if (promo.type === 'NXM') return [BigInt(Math.trunc(Number(promo.fixed_qty) || 0)), unit * BigInt(Math.trunc(Number(promo.pay_qty) || 0))];
        return [2n, 2n * unit - (unit * pctOf(promo)) / 10000n];
    }

    // line: { productId, categoryId, fractional, qty (escala), listPrice (escala) }
    function evaluateLine(line, promos, combo) {
        const qty = line.qty;
        let price = line.listPrice;
        const contrib = new Map();
        const add = (id, v) => contrib.set(id, (contrib.get(id) || 0n) + v);
        let special = null;
        promos.forEach((p) => {
            if (p.type !== 'SPECIAL_PRICE') return;
            const sp = toFixed(p.fixed_price);
            if (sp < price && (special === null || sp < toFixed(special.fixed_price))) special = p;
        });
        if (special) {
            const sp = toFixed(special.fixed_price);
            add(special.id, ((price - sp) * qty) / ONE);
            price = sp;
        }
        let rest = qty;
        let fixedPart = 0n;
        let packed = false;
        if (combo) {
            add(combo.promo.id, (combo.units * price) / ONE - combo.charged);
            rest = qty - combo.units;
            fixedPart = combo.charged;
            packed = true;
        } else {
            let best = null;
            promos.forEach((p) => {
                if (!PACK_TYPES.includes(p.type)) return;
                const [size, packPrice] = packFor(p, price);
                if (size <= 0n || qty < size * ONE) return;
                const packs = qty / (size * ONE);
                const saving = packs * (size * price - packPrice);
                if (saving > 0n && (best === null || saving > best.saving)) best = { saving, promo: p, packs, size, packPrice };
            });
            if (best) {
                add(best.promo.id, best.saving);
                rest = qty - best.packs * best.size * ONE;
                fixedPart = best.packs * best.packPrice;
                packed = true;
            }
        }
        promos.forEach((p) => {
            if (!PERCENT_TYPES.includes(p.type)) return;
            const cut = (price * pctOf(p)) / 10000n;
            if (rest > 0n) add(p.id, (rest * cut) / ONE);
            price -= cut;
        });
        if (packed) return { subtotal: money(fixedPart + (rest * price) / ONE), contrib, unit: null };
        const unit = money(price);
        return { subtotal: money((unit * qty) / ONE), contrib, unit };
    }

    function allocate(contrib, savings) {
        const alloc = new Map();
        contrib.forEach((v, id) => { if (v !== 0n) alloc.set(id, money(v)); });
        let sum = 0n;
        alloc.forEach((v) => { sum += v; });
        const diff = savings - sum;
        if (diff !== 0n && alloc.size) {
            const last = [...alloc.keys()].pop();
            alloc.set(last, alloc.get(last) + diff);
        }
        [...alloc.keys()].forEach((id) => { if (alloc.get(id) === 0n) alloc.delete(id); });
        return alloc;
    }

    function combos(lines, specs, basePrice, packBest) {
        const first = new Map();
        lines.forEach((l, i) => { if (!first.has(l.productId)) first.set(l.productId, i); });
        const candidates = [];
        specs.forEach((p) => {
            if (p.type !== 'COMBO' || !(p.combo || []).length) return;
            const idx = p.combo.map(([pid]) => first.get(Number(pid)));
            if (idx.some((i) => i === undefined || lines[i].fractional)) return;
            let n = null;
            idx.forEach((i, k) => {
                const can = lines[i].qty / (BigInt(p.combo[k][1]) * ONE);
                n = n === null || can < n ? can : n;
            });
            if (!n || n < 1n) return;
            const gross = idx.map((i, k) => n * BigInt(p.combo[k][1]) * basePrice[i]);
            const price = toFixed(p.fixed_price);
            const saving = gross.reduce((a, g) => a + g, 0n) - n * price;
            if (saving <= 0n) return;
            candidates.push({ saving, promo: p, idx, n, gross, price });
        });
        candidates.sort((a, b) => (a.saving === b.saving ? a.promo.id - b.promo.id : (a.saving > b.saving ? -1 : 1)));
        const claimed = new Map();
        candidates.forEach((c) => {
            if (c.idx.some((i) => claimed.has(i))) return;
            if (c.saving <= c.idx.reduce((a, i) => a + (packBest[i] || 0n), 0n)) return;
            const charged = splitCents(cents(c.n * c.price), c.gross.map((g) => cents(g)));
            c.idx.forEach((i, k) => claimed.set(i, { promo: c.promo, units: c.n * BigInt(c.promo.combo[k][1]) * ONE, charged: fromCents(charged[k]) }));
        });
        return claimed;
    }

    function priceLines(lines, active) {
        const lineSpecs = active.filter((p) => LINE_TYPES.includes(p.type));
        const basePrice = [];
        const packBest = [];
        lines.forEach((line, i) => {
            const mine = lineSpecs.filter((p) => targets(p, line) && p.combinable !== false);
            let price = line.listPrice;
            mine.forEach((p) => { if (p.type === 'SPECIAL_PRICE' && toFixed(p.fixed_price) < price) price = toFixed(p.fixed_price); });
            basePrice[i] = price;
            let best = 0n;
            mine.forEach((p) => {
                if (!PACK_TYPES.includes(p.type)) return;
                const [size, packPrice] = packFor(p, price);
                if (size > 0n && line.qty >= size * ONE) {
                    const saving = (line.qty / (size * ONE)) * (size * price - packPrice);
                    if (saving > best) best = saving;
                }
            });
            packBest[i] = best;
        });
        const claimed = combos(lines, active.filter((p) => p.type === 'COMBO'), basePrice, packBest);
        return lines.map((line, i) => {
            const mine = lineSpecs.filter((p) => targets(p, line));
            const combo = claimed.get(i);
            let options;
            if (combo) options = combo.promo.combinable !== false ? [mine.filter((p) => p.combinable !== false && !PACK_TYPES.includes(p.type))] : [[]];
            else options = [mine.filter((p) => p.combinable !== false), ...mine.filter((p) => p.combinable === false).map((p) => [p])];
            let best = null;
            options.forEach((option) => {
                const r = evaluateLine(line, option, combo);
                if (best === null || r.subtotal < best.subtotal) best = { ...r, option };
            });
            const full = money((line.listPrice * line.qty) / ONE);
            const savings = full - best.subtotal;
            return {
                key: line.key, qty: line.qty, listPrice: line.listPrice, subtotal: best.subtotal, savings,
                alloc: allocate(best.contrib, savings), unit: best.unit,
                exclusive: Boolean(combo && combo.promo.combinable === false) || best.option.some((p) => p.combinable === false),
            };
        });
    }

    function applyCaps(results, specs) {
        specs.forEach((p) => {
            if (p.cap == null || p.cap === '') return;
            const cap = money(toFixed(p.cap));
            const holders = results.filter((r) => r.alloc.get(p.id));
            const total = holders.reduce((a, r) => a + r.alloc.get(p.id), 0n);
            if (total <= cap) return;
            const back = splitCents(cents(total - cap), holders.map((r) => cents(r.alloc.get(p.id))));
            holders.forEach((r, k) => {
                const amount = fromCents(back[k]);
                r.alloc.set(p.id, r.alloc.get(p.id) - amount);
                r.subtotal += amount;
                r.savings -= amount;
                r.unit = null;
            });
        });
    }

    function orderLevel(results, lines, active, ctx) {
        const ordered = [...active.filter((p) => p.type === 'CART_TOTAL'), ...active.filter((p) => p.type === 'PAYMENT_METHOD')];
        ordered.forEach((p) => {
            const eligible = results.filter((r, i) => targets(p, lines[i]) && r.subtotal > 0n && !r.exclusive && (p.combinable !== false || !r.alloc.size));
            const base = eligible.reduce((a, r) => a + r.subtotal, 0n);
            if (base <= 0n) return;
            let reach = base;
            if (p.type === 'CART_TOTAL') {
                if (base < toFixed(p.min_total)) return;
            } else {
                const pays = ctx.payments || [];
                if (pays.length > 1 && pays.every((x) => x[1] != null)) {
                    const others = pays.filter((x) => String(x[0]) !== String(p.method_id)).reduce((a, x) => a + toFixed(x[1]), 0n);
                    const totalNow = results.reduce((a, r) => a + r.subtotal, 0n) + (ctx.adjust || 0n);
                    reach = totalNow - others;
                    if (reach > base) reach = base;
                    if (reach < 0n) reach = 0n;
                }
            }
            let discount = divRound(cents(reach) * pctOf(p), 10000n);
            if (p.cap != null && p.cap !== '') { const cap = cents(toFixed(p.cap)); if (discount > cap) discount = cap; }
            if (discount > cents(base)) discount = cents(base);
            if (discount <= 0n) return;
            const shares = splitCents(discount, eligible.map((r) => cents(r.subtotal)));
            eligible.forEach((r, k) => {
                const amount = fromCents(shares[k]);
                if (amount) {
                    r.subtotal -= amount;
                    r.savings += amount;
                    r.alloc.set(p.id, (r.alloc.get(p.id) || 0n) + amount);
                    r.unit = null;
                }
                if (p.combinable === false) r.exclusive = true;
            });
        });
    }

    function compute(lines, specs, ctx) {
        const active = [];
        const dropped = {};
        [...specs].sort((a, b) => a.id - b.id).forEach((p) => {
            const [ok, reason] = status(p, ctx);
            if (ok) active.push(p);
            else if (reason) dropped[p.id] = reason;
        });
        const results = priceLines(lines, active);
        applyCaps(results, active.filter((p) => LINE_TYPES.includes(p.type) || p.type === 'COMBO'));
        orderLevel(results, lines, active, ctx);
        const perPromo = new Map();
        results.forEach((r) => {
            if (r.subtotal < 0n) { r.subtotal = 0n; r.unit = null; }
            if (r.unit === null) r.unit = r.qty ? fromCents(divRound(cents(r.subtotal) * ONE, r.qty)) : 0n;
            r.alloc.forEach((v, id) => perPromo.set(id, (perPromo.get(id) || 0n) + v));
        });
        active.forEach((p) => {
            const picked = p.type === 'COUPON' ? (ctx.coupons || []).includes(p.coupon) : Object.prototype.hasOwnProperty.call(ctx.chosen || {}, String(p.id));
            if (picked && (p.mode === 'CHOOSE' || p.type === 'COUPON') && !perPromo.get(p.id)) dropped[p.id] = REASONS.notApplicable;
        });
        const total = results.reduce((a, r) => a + r.subtotal, 0n);
        const savings = results.reduce((a, r) => a + r.savings, 0n);
        return { lines: results, total, savings, perPromo, dropped, available: [] };
    }

    /**
     * SPEC-37: precio de toda la venta (la misma cuenta que price_sale del servidor).
     * cartLines: [{ productId, categoryId, fractional, price, qty }]  (price y qty como texto o número)
     * ctx: { now (localNow()), payments: [[methodId, monto|null]], chosen: {id: respaldo}, coupons: ['CODIGO'],
     *        customerGroup, removed: [ids], adjust (−descuento −puntos +recargo, en pesos) }
     * Devuelve { lines: [{ unitCents, subtotalCents, savingsCents, alloc: Map(id → centavos), labels }],
     *            totalCents, savingsCents, perPromo: Map(id → centavos), dropped: {id: motivo}, available }
     */
    function priceSale(cartLines, promotions, ctx, options) {
        ctx = { ...(ctx || {}) };
        ctx.now = ctx.now || localNow();
        ctx.adjust = ctx.adjust == null ? 0n : (typeof ctx.adjust === 'bigint' ? ctx.adjust : toFixed(ctx.adjust));
        const specs = (promotions || []).map((p, i) => ({ ...p, id: p.id == null ? i + 1 : Number(p.id), coupon: String(p.coupon || '').toUpperCase() }));
        const names = new Map(specs.map((p) => [p.id, p.name]));
        const lines = cartLines.map((l, i) => ({
            key: i, productId: Number(l.productId),
            categoryId: l.categoryId == null || l.categoryId === '' ? null : Number(l.categoryId),
            fractional: Boolean(l.fractional), listPrice: toFixed(l.price),
            qty: divRound(toFixed(l.qty), 10n ** BigInt(SCALE - 3)) * 10n ** BigInt(SCALE - 3),
        }));
        const out = (result) => ({
            lines: result.lines.map((r) => ({
                unitCents: cents(r.unit), subtotalCents: cents(r.subtotal), savingsCents: cents(r.savings),
                alloc: new Map([...r.alloc].map(([id, v]) => [id, cents(v)])),
                labels: [...r.alloc.keys()].filter((id) => r.alloc.get(id) > 0n).map((id) => names.get(id) || ''),
            })),
            totalCents: cents(result.total), savingsCents: cents(result.savings),
            perPromo: new Map([...result.perPromo].filter(([, v]) => v !== 0n).sort((a, b) => a[0] - b[0]).map(([id, v]) => [id, cents(v)])),
            dropped: result.dropped, available: result.available, names,
        });
        const result = compute(lines, specs, ctx);
        if (!options || options.available !== false) {
            [...specs].sort((a, b) => a.id - b.id).forEach((p) => {
                if (p.mode !== 'CHOOSE' || p.type === 'COUPON' || Object.prototype.hasOwnProperty.call(ctx.chosen || {}, String(p.id))) return;
                const trial = { ...ctx, chosen: { ...(ctx.chosen || {}), [p.id]: 'x' } };
                if (!status(p, trial)[0]) return;
                const other = compute(lines, specs, trial);
                const saving = result.total - other.total;
                if (saving > 0n) result.available.push({ id: p.id, name: p.name, savingCents: cents(saving), requires_proof: Boolean(p.requires_proof), type: p.type });
            });
        }
        return out(result);
    }

    /**
     * Compatibilidad: un renglón solo con las promociones automáticas (sales.services.price_line).
     * line: { productId, categoryId, price, qty }. Devuelve { unitCents, subtotalCents, savingsCents, labels }.
     */
    function priceLine(line, promotions, today) {
        const now = today ? { ...today, time: today.time || localNow().time } : localNow();
        const r = priceSale([line], promotions, { now }, { available: false });
        const l = r.lines[0];
        return { unitCents: l.unitCents, subtotalCents: l.subtotalCents, savingsCents: l.savingsCents, labels: l.labels };
    }

    const api = { priceLine, priceSale, splitCents, localToday, localNow, toFixed, toCents, divRound, centsToNumber, isCurrent };
    if (typeof module === 'object' && module.exports) module.exports = api;
    else root.ImpulsoPricing = api;
})(typeof window !== 'undefined' ? window : globalThis);
