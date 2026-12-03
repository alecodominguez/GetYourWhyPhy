// 1. Search Bar Logic: fuzzy match (see fuzzy.js) so typos like "libary"
// or "mian lib" still find the right building's reports.
// Nicknames come from the search dropdown's data-aliases ("nfc", "the rec").
let aliasMap = null;
function buildingAliases(name) {
    if (!aliasMap) {
        aliasMap = new Map();
        document.querySelectorAll("#campusList li").forEach(li => {
            aliasMap.set(li.dataset.value, (li.dataset.aliases || "").split("|").filter(Boolean));
        });
    }
    return aliasMap.get(name) || [];
}

// Filters both the building ranking and the recent-reports table. A match
// beyond the "top N" cut is shown even while the list is collapsed.
function filterBuildings() {
    const query = document.getElementById("locationSearch").value.trim();
    [["ranking", "rankingEmpty"], ["recent", "recentEmpty"]].forEach(([listId, emptyId]) => {
        const list = document.getElementById(listId);
        if (!list) return;
        let shown = 0;
        list.querySelectorAll("[data-building]").forEach(item => {
            const name = item.dataset.building;
            const hit = !query || WhyPhyFuzzy.match(query, name, buildingAliases(name)) !== null;
            item.style.display = hit ? "" : "none";
            item.classList.toggle("match", Boolean(query) && hit);
            if (hit) shown++;
        });
        const empty = document.getElementById(emptyId);
        if (empty) empty.hidden = shown > 0;
        // "Show all" means nothing while a search is narrowing the list.
        const toggle = document.querySelector(`[data-expands="${listId}"]`);
        if (toggle) toggle.hidden = Boolean(query);
    });
}

// "Show all N buildings" / "Show more" toggles.
function initExpanders() {
    document.querySelectorAll("[data-expands]").forEach(btn => {
        const list = document.getElementById(btn.dataset.expands);
        btn.setAttribute("aria-controls", list.id);
        btn.setAttribute("aria-expanded", "false");
        btn.addEventListener("click", () => {
            const expanded = list.classList.toggle("expanded");
            btn.setAttribute("aria-expanded", String(expanded));
            btn.textContent = expanded ? btn.dataset.less : btn.dataset.more;
        });
    });
}

// 2. Relative Time Logic
function updateTime() {
    const elements = document.querySelectorAll('.time-ago');
    const now = new Date();

    elements.forEach(el => {
        const timestamp = el.getAttribute('data-timestamp');
        // The server sends UTC with a trailing "Z" (see utc_iso in server.py).
        // Without the Z, browsers parse it as LOCAL time and every report
        // looked 7 hours newer than it was in Arizona.
        const recordDate = new Date(timestamp);
        const diff = Math.floor((now - recordDate) / 1000);

        if (isNaN(diff)) return; // is skipped if date is invalid

        if (diff < 60) el.innerText = "Just now";
        else if (diff < 3600) el.innerText = Math.floor(diff / 60) + "m ago";
        else if (diff < 86400) el.innerText = Math.floor(diff / 3600) + "h ago";
        else el.innerText = Math.floor(diff / 86400) + "d ago";
    });
}

// 1st run and every minute update
document.addEventListener('DOMContentLoaded', () => {
    initExpanders();
    updateTime();
    setInterval(updateTime, 60000);
});