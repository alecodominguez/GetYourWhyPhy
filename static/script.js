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

function filterTable() {
    const query = document.getElementById("locationSearch").value;
    const rows = document.querySelectorAll("tbody tr");

    rows.forEach(row => {
        const locationCell = row.getElementsByTagName("td")[0];
        if (locationCell) {
            const text = (locationCell.textContent || locationCell.innerText).trim();
            const hit = WhyPhyFuzzy.match(query, text, buildingAliases(text));
            row.style.display = hit !== null ? "" : "none";
        }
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
    updateTime();
    setInterval(updateTime, 60000);
});