/* Rehearsal marketing subscription: local illustrative calculation only. */
(function () {
    "use strict";
    const bounded = (value, max) => {
        if (String(value).trim() === "") return null;
        const n = Number(value);
        return Number.isFinite(n) && n >= 0 && n <= max ? n : null;
    };
    function calculate(rate, hours, margin, price) {
        const r = bounded(rate, 1000000);
        const h = bounded(hours, 10000);
        const m = bounded(margin, 100);
        const p = bounded(price, 1000000);
        if ([r, h, m, p].includes(null)) return null;
        const contribution = r * m / 100;
        return {
            revenue: r * h,
            net: contribution * h - p,
            breakEven: p === 0 ? 0 : contribution === 0 ? null : Math.ceil(p / contribution),
        };
    }
    if (typeof module !== "undefined" && module.exports) module.exports = calculate;
    if (typeof document === "undefined") return;
    const form = document.querySelector("[data-rehearsal-calc]");
    if (!form) return;
    const money = n => new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 2}).format(n) + " ₽";
    const net = form.querySelector("[data-rehearsal-net]");
    const revenue = form.querySelector("[data-rehearsal-revenue]");
    const breakEven = form.querySelector("[data-rehearsal-break-even]");
    const update = () => {
        const value = calculate(form.elements.rate.value, form.elements.hours.value, form.elements.margin.value, form.dataset.monthlyPrice);
        net.textContent = value ? money(value.net) : "Проверьте значения";
        revenue.textContent = value ? money(value.revenue) : "—";
        breakEven.textContent = !value ? "—" : value.breakEven === null ? "Не окупается при этих условиях" : String(value.breakEven);
    };
    form.addEventListener("input", update);
    form.addEventListener("submit", event => event.preventDefault());
    update();
})();
