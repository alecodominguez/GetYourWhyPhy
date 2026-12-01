/*
 * building-picker.js - type-to-filter building chooser for WhyPhy Web Lite.
 *
 * The campus list is too long to scroll through in a <select>, so this turns
 * a text box into a filtered list. The chosen building is written to the
 * hidden #building input, which lite.js reads; a building only counts once it
 * is picked from the list, so free-typed text never reaches the leaderboard.
 */
(function () {
    const input = document.getElementById("buildingSearch");
    const hidden = document.getElementById("building");
    const list = document.getElementById("buildingList");
    if (!input || !hidden || !list) return;

    const items = Array.from(list.querySelectorAll("li"));
    const empty = document.getElementById("buildingEmpty");
    let active = -1;

    const norm = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    items.forEach((li) => { li.dataset.search = norm(li.dataset.value); });

    function visibleItems() {
        return items.filter((li) => !li.hidden);
    }

    function setActive(i) {
        const vis = visibleItems();
        items.forEach((li) => li.classList.remove("active"));
        active = vis.length ? (i + vis.length) % vis.length : -1;
        if (active >= 0) {
            vis[active].classList.add("active");
            vis[active].scrollIntoView({block: "nearest"});
            input.setAttribute("aria-activedescendant", vis[active].id);
        } else {
            input.removeAttribute("aria-activedescendant");
        }
    }

    function filter() {
        // Every typed word must appear somewhere in the name, in any order,
        // so "atmos" or "phys sci" both find "PAS(Phys-Atmos Sciences)".
        const words = norm(input.value).split(" ").filter(Boolean);
        let shown = 0;
        items.forEach((li) => {
            const match = words.every((w) => li.dataset.search.includes(w));
            li.hidden = !match;
            if (match) shown++;
        });
        empty.hidden = shown > 0;
        setActive(words.length ? 0 : -1);
    }

    function open() {
        list.hidden = false;
        input.setAttribute("aria-expanded", "true");
    }

    function close() {
        list.hidden = true;
        empty.hidden = true;
        input.setAttribute("aria-expanded", "false");
    }

    function choose(li) {
        hidden.value = li.dataset.value;
        input.value = li.dataset.value;
        input.classList.add("chosen");
        close();
    }

    input.addEventListener("input", () => {
        hidden.value = "";            // typing again un-picks the building
        input.classList.remove("chosen");
        filter();
        open();
    });

    input.addEventListener("focus", () => {
        if (!hidden.value) { filter(); open(); }
        else input.select();
    });

    input.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown") { e.preventDefault(); open(); setActive(active + 1); }
        else if (e.key === "ArrowUp") { e.preventDefault(); open(); setActive(active - 1); }
        else if (e.key === "Enter") {
            const vis = visibleItems();
            if (!list.hidden && active >= 0 && vis[active]) { e.preventDefault(); choose(vis[active]); }
        } else if (e.key === "Escape") { close(); }
    });

    // mousedown (not click) so the choice lands before the input loses focus
    list.addEventListener("mousedown", (e) => {
        const li = e.target.closest("li");
        if (li) { e.preventDefault(); choose(li); }
    });

    input.addEventListener("blur", () => {
        close();
        // If what's typed exactly matches a building, accept it.
        if (!hidden.value) {
            const exact = items.find((li) => norm(li.dataset.value) === norm(input.value));
            if (exact) choose(exact);
        }
    });
})();
