/*
 * fuzzy.js - forgiving building-name matching for WhyPhy's searches.
 *
 * WhyPhyFuzzy.score(query, name) returns a number (higher = better match)
 * or null when the name doesn't match at all. Each typed word must match
 * some word in the name, in any order, by one of (best first):
 *   - prefix        "lib"      -> "Library"
 *   - substring     "brary"    -> "Library"
 *   - small typo    "libary", "mian", "enginering"
 *                   (1 edit for 4-5 letters, 2 for 6+; swapped letters count as 1)
 *   - abbreviation  "sci eng"  -> "Science & Engineering", "lbry" -> "Library"
 * Words of 1-3 letters must match exactly as a prefix/substring, so short
 * queries don't match everything. WhyPhyFuzzy.match() also checks a
 * building's nicknames ("nfc", "the rec").
 */
(function (global) {
    function normalize(s) {
        return String(s).toLowerCase().replace(/&/g, " and ").replace(/[^a-z0-9]+/g, " ").trim();
    }

    // Optimal string alignment distance (Levenshtein + adjacent swaps),
    // stopping early once it can't come in under `max`.
    function editDistance(a, b, max) {
        if (Math.abs(a.length - b.length) > max) return max + 1;
        let prev2 = null;
        let prev = Array.from({length: b.length + 1}, (_, j) => j);
        for (let i = 1; i <= a.length; i++) {
            const cur = [i];
            let rowMin = i;
            for (let j = 1; j <= b.length; j++) {
                const cost = a[i - 1] === b[j - 1] ? 0 : 1;
                let v = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost);
                if (prev2 && i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) {
                    v = Math.min(v, prev2[j - 2] + 1);
                }
                cur.push(v);
                rowMin = Math.min(rowMin, v);
            }
            if (rowMin > max) return max + 1;
            prev2 = prev;
            prev = cur;
        }
        return prev[b.length];
    }

    function isSubsequence(word, token) {
        if (word[0] !== token[0]) return false;
        let i = 0;
        for (const ch of token) if (ch === word[i]) i++;
        return i === word.length;
    }

    function wordScore(word, token) {
        if (token.startsWith(word)) return 4;
        if (token.includes(word)) return 3;
        if (word.length < 4) return 0;
        const max = word.length >= 6 ? 2 : 1;
        // Compare against the whole word and against its same-length start,
        // so a typo in a half-typed word ("enginer") still matches.
        let d = editDistance(word, token, max);
        for (let len = word.length - 1; len <= word.length + 1 && d > 0; len++) {
            if (len > 0 && len < token.length) d = Math.min(d, editDistance(word, token.slice(0, len), max));
        }
        if (d <= max) return 2.5 - d * 0.5;
        if (isSubsequence(word, token)) return 1;
        return 0;
    }

    function prepare(name) {
        const norm = normalize(name);
        return {norm, tokens: norm.split(" "), compact: norm.replace(/ /g, "")};
    }

    const cache = new Map();

    function score(query, name) {
        const words = normalize(query).split(" ").filter(Boolean);
        if (!words.length) return 0;
        let target = cache.get(name);
        if (!target) { target = prepare(name); cache.set(name, target); }

        let total = 0;
        for (const w of words) {
            let best = 0;
            for (const t of target.tokens) best = Math.max(best, wordScore(w, t));
            // Words typed without spaces ("mainlibrary") still match.
            if (!best && w.length >= 4 && target.compact.includes(w)) best = 3;
            if (!best) return null;
            total += best;
        }
        const q = words.join(" ");
        if (target.norm.startsWith(q)) total += 2;     // whole name starts with what was typed
        if (target.norm === q) total += 5;             // exact name
        return total;
    }

    // Best match across a building's official name and its nicknames
    // (locations.py ALIASES). Returns {score, alias} or null; alias is the
    // nickname that matched when it beat the official name, else null.
    function match(query, name, aliases) {
        let best = null;
        const s = score(query, name);
        if (s !== null) best = {score: s, alias: null};
        for (const a of aliases || []) {
            const sa = score(query, a);
            if (sa !== null && (!best || sa > best.score)) best = {score: sa, alias: a};
        }
        return best;
    }

    global.WhyPhyFuzzy = {score, match, normalize};
})(window);
