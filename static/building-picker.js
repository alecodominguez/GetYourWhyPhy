/*
 * building-picker.js - type-to-search building chooser, used by both the
 * leaderboard's "Find a Study Spot" box and Web Lite's building field.
 *
 * Markup: a .picker wrapper containing an input.picker-input, a ul.picker-list
 * of <li data-value="Building">, a .picker-empty message, and optionally an
 * input[type=hidden]. Matching and ranking come from fuzzy.js, so typos
 * ("libary"), swapped letters ("mian") and abbreviations ("sci eng") work.
 *
 * With a hidden input (Web Lite), only a building picked from the list is
 * written to it, so free-typed text never reaches the leaderboard. Without
 * one (leaderboard search), the box is a live filter and fires "input" events
 * as usual; picking a suggestion fills the box and re-fires "input".
 */
(function () {
    function initPicker(root) {
        const input = root.querySelector(".picker-input");
        const list = root.querySelector(".picker-list");
        const empty = root.querySelector(".picker-empty");
        const hidden = root.querySelector('input[type="hidden"]');
        if (!input || !list) return;

        const items = Array.from(list.querySelectorAll("li"));
        const alphabetical = items.slice();
        let visible = [];
        let active = -1;

        function setActive(i) {
            items.forEach((li) => li.classList.remove("active"));
            active = visible.length && i >= 0 ? i % visible.length : -1;
            if (active >= 0) {
                visible[active].classList.add("active");
                visible[active].scrollIntoView({block: "nearest"});
                input.setAttribute("aria-activedescendant", visible[active].id);
            } else {
                input.removeAttribute("aria-activedescendant");
            }
        }

        function filter() {
            const q = input.value;
            const hasQuery = WhyPhyFuzzy.normalize(q) !== "";
            let ranked;
            if (!hasQuery) {
                ranked = alphabetical.map((li) => ({li, s: 0}));
            } else {
                ranked = alphabetical
                    .map((li) => ({li, s: WhyPhyFuzzy.score(q, li.dataset.value)}))
                    .filter((r) => r.s !== null)
                    .sort((a, b) => b.s - a.s);   // stable sort keeps A-Z among ties
            }
            const shown = new Set(ranked.map((r) => r.li));
            items.forEach((li) => { li.hidden = !shown.has(li); });
            ranked.forEach((r) => list.appendChild(r.li));   // best matches first
            visible = ranked.map((r) => r.li);
            if (empty) empty.hidden = visible.length > 0;
            setActive(hasQuery ? 0 : -1);
        }

        function open() {
            list.hidden = false;
            input.setAttribute("aria-expanded", "true");
        }

        function close() {
            list.hidden = true;
            if (empty) empty.hidden = true;
            input.setAttribute("aria-expanded", "false");
        }

        function choose(li) {
            input.value = li.dataset.value;
            if (hidden) {
                hidden.value = li.dataset.value;
                input.classList.add("chosen");
            } else {
                input.dispatchEvent(new Event("input", {bubbles: true}));
            }
            close();
        }

        input.addEventListener("input", (e) => {
            if (!e.isTrusted) return;          // our own re-fire from choose()
            if (hidden) {
                hidden.value = "";             // typing again un-picks the building
                input.classList.remove("chosen");
            }
            filter();
            open();
        });

        input.addEventListener("focus", () => {
            if (hidden && hidden.value) { input.select(); return; }
            filter();
            open();
        });

        input.addEventListener("keydown", (e) => {
            if (e.key === "ArrowDown") { e.preventDefault(); open(); setActive(active + 1); }
            else if (e.key === "ArrowUp") { e.preventDefault(); open(); setActive(active <= 0 ? visible.length - 1 : active - 1); }
            else if (e.key === "Enter") {
                if (!list.hidden && active >= 0 && visible[active]) { e.preventDefault(); choose(visible[active]); }
            } else if (e.key === "Escape") { close(); }
        });

        // mousedown (not click) so the choice lands before the input loses focus
        list.addEventListener("mousedown", (e) => {
            const li = e.target.closest("li");
            if (li) { e.preventDefault(); choose(li); }
        });

        input.addEventListener("blur", () => {
            close();
            // In pick-only mode, accept text that names a building exactly.
            if (hidden && !hidden.value) {
                const n = WhyPhyFuzzy.normalize(input.value);
                const exact = items.find((li) => WhyPhyFuzzy.normalize(li.dataset.value) === n);
                if (exact) choose(exact);
            }
        });
    }

    document.querySelectorAll(".picker").forEach(initPicker);
})();
