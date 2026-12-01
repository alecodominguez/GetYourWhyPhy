/*
 * locate-building.js - WhyPhy Web Lite: find the visitor's building from the
 * browser's location (the "Allow location?" prompt), and check up front
 * whether they're on UA's network.
 *
 * Privacy: the coordinates never leave this tab. They're compared against
 * /static/campus-buildings.json (building outlines from UA's public campus
 * map) right here, and only the chosen building name is ever submitted.
 *
 * Accuracy: phones usually report within ~5-20 m, laptops (Wi-Fi based)
 * ~20-100 m. So the closest building is filled in automatically and the next
 * closest ones are offered as one-tap corrections.
 */
(function () {
    const OFF_CAMPUS_METERS = 400;   // farther than this from every building = not on campus
    const AT_BUILDING_METERS = 5;    // outlines are simplified ~3 m, so "at the wall" counts as inside
    let outlinesPromise = null;

    function loadOutlines() {
        if (!outlinesPromise) {
            outlinesPromise = fetch("/static/campus-buildings.json")
                .then((r) => { if (!r.ok) throw new Error("couldn't load building map"); return r.json(); })
                .then((d) => d.buildings);
        }
        return outlinesPromise;
    }

    // Local flat projection in meters around the visitor (fine at campus scale).
    function projector(lat0, lon0) {
        const kx = 111320 * Math.cos(lat0 * Math.PI / 180), ky = 110540;
        return (p) => [(p[0] - lon0) * kx, (p[1] - lat0) * ky];   // p = [lon, lat]
    }

    function insideRing(ring) {   // ring in local meters; is the origin (visitor) inside?
        let inside = false;
        for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
            const [xi, yi] = ring[i], [xj, yj] = ring[j];
            if ((yi > 0) !== (yj > 0) && 0 < ((xj - xi) * (0 - yi)) / (yj - yi) + xi) inside = !inside;
        }
        return inside;
    }

    function distToRing(ring) {   // shortest distance from the origin to the ring's edge
        let best = Infinity;
        for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
            const [ax, ay] = ring[j], [bx, by] = ring[i];
            const dx = bx - ax, dy = by - ay, len2 = dx * dx + dy * dy;
            const t = len2 ? Math.max(0, Math.min(1, -(ax * dx + ay * dy) / len2)) : 0;
            best = Math.min(best, Math.hypot(ax + t * dx, ay + t * dy));
        }
        return best;
    }

    function rankBuildings(buildings, lat, lon) {
        const proj = projector(lat, lon);
        return buildings.map((b) => {
            let d = Infinity;
            for (const ring of b.rings) {
                const local = ring.map(proj);
                d = Math.min(d, insideRing(local) ? 0 : distToRing(local));
            }
            return {name: b.name, meters: d};
        }).sort((a, b) => a.meters - b.meters);
    }

    function getPosition() {
        return new Promise((resolve, reject) => {
            if (!navigator.geolocation) return reject({code: "unsupported"});
            navigator.geolocation.getCurrentPosition(resolve, reject,
                {enableHighAccuracy: true, timeout: 15000, maximumAge: 30000});
        });
    }

    // ---- page wiring --------------------------------------------------------
    const statusEl = document.getElementById("locateStatus");
    const choicesEl = document.getElementById("locateChoices");
    const btn = document.getElementById("locateBtn");
    const picker = document.querySelector(".picker");

    function say(html, tone) {
        statusEl.innerHTML = html;
        statusEl.className = "locate-status" + (tone ? " " + tone : "");
        statusEl.hidden = !html;
    }

    function offerChoices(names) {
        choicesEl.innerHTML = "";
        choicesEl.hidden = !names.length;
        if (!names.length) return;
        const label = document.createElement("span");
        label.textContent = "Not right? ";
        choicesEl.appendChild(label);
        names.forEach((name) => {
            const chip = document.createElement("button");
            chip.type = "button";
            chip.className = "chip";
            chip.textContent = name;
            chip.addEventListener("click", () => {
                picker.pickerChoose(name);
                say(`Building set to <strong>${escapeHtml(name)}</strong>.`, "ok");
                offerChoices([]);
            });
            choicesEl.appendChild(chip);
        });
    }

    function escapeHtml(s) {
        return s.replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
    }

    /*
     * Ask for location, pick the best building, offer alternatives.
     * Resolves to {name, confident} or null if nothing was picked.
     */
    async function locate() {
        btn.disabled = true;
        say("Finding your building&hellip;");
        offerChoices([]);
        try {
            const [pos, buildings] = await Promise.all([getPosition(), loadOutlines()]);
            const {latitude, longitude, accuracy} = pos.coords;
            const ranked = rankBuildings(buildings, latitude, longitude);
            const best = ranked[0];

            if (!best || best.meters > OFF_CAMPUS_METERS) {
                say("You don't appear to be on campus right now, so we couldn't match a building. " +
                    "Web Lite results only count from campus.", "warn");
                return null;
            }

            // Everything within the location's margin of error is a plausible answer.
            const margin = Math.min(Math.max(accuracy, 10), 150) + 10;
            const plausible = ranked.filter((r) => r.meters <= margin).slice(0, 4);
            const pick = plausible[0] || best;
            const others = (plausible.length ? plausible : ranked.slice(0, 3)).slice(1).map((r) => r.name);
            const atBuilding = pick.meters <= AT_BUILDING_METERS;
            const confident = atBuilding && (accuracy <= 50 || others.length === 0);

            picker.pickerChoose(pick.name);
            const where = atBuilding ? "You're at" : `Closest building (${Math.round(pick.meters)} m away):`;
            say(`${where} <strong>${escapeHtml(pick.name)}</strong> ` +
                `<span class="accuracy">(location accurate to about ${Math.round(accuracy)} m)</span>`, "ok");
            offerChoices(others);
            return {name: pick.name, confident};
        } catch (err) {
            const code = err && err.code;
            if (code === 1) say("Location is blocked for this site. Type your building below instead, " +
                                "or allow location in your browser's site settings.", "warn");
            else if (code === "unsupported") say("This browser can't share its location. Type your building below.", "warn");
            else say("Couldn't get your location just now. Type your building below, or try again.", "warn");
            return null;
        } finally {
            btn.disabled = false;
        }
    }

    btn.addEventListener("click", () => { locate(); });

    // If the visitor already allowed location for this site, find the building
    // straight away; otherwise wait for a tap, so the prompt never appears unasked.
    if (navigator.permissions && navigator.permissions.query) {
        navigator.permissions.query({name: "geolocation"})
            .then((p) => { if (p.state === "granted" && !document.getElementById("building").value) locate(); })
            .catch(() => {});
    }

    // ---- campus network check ---------------------------------------------
    // The server is the real gatekeeper (it rejects off-campus submissions);
    // this just warns before someone spends 30 seconds on a test that won't count.
    const notice = document.getElementById("campusNotice");
    const runBtn = document.getElementById("runBtn");
    window.whyphyOnCampus = null;

    async function checkCampus() {
        try {
            const r = await fetch("/api/campus-check", {cache: "no-store"});
            const {on_campus_network} = await r.json();
            window.whyphyOnCampus = on_campus_network;
            notice.hidden = on_campus_network;
            runBtn.disabled = !on_campus_network;
        } catch (e) {
            window.whyphyOnCampus = null;   // unknown: let the server decide
        }
    }
    document.getElementById("campusRecheck").addEventListener("click", (e) => { e.preventDefault(); checkCampus(); });
    checkCampus();

    window.WhyPhyLocate = {locate};
})();
