/* MATCHIQ_MULTI_VOICE_V1 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const apiBase = String(window.MIQ_API_BASE || window.location.origin)
    .replace(/\/+$/, "").replace(/\/api$/, "");
  const chosen = new Set();
  let voiceEnabled = true;
  let voiceUnlocked = false;
  let voicePending = false;
  let voiceTimer = null;
  let expiryTimer = null;
  let latestSelection = "";
  let busy = false;

  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);

  const norm = (s) => String(s ?? "").normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "").toLowerCase()
    .replace(/[_-]+/g, " ").replace(/\s+/g, " ").trim();

  function num(value) {
    if (typeof value === "number" && Number.isFinite(value)) return value;
    if (typeof value === "string" && value.trim() && Number.isFinite(Number(value))) {
      return Number(value);
    }
    return null;
  }

  function prob(value) {
    const n = num(value);
    if (n === null || n < 0) return null;
    const p = n <= 1 ? n * 100 : n;
    return p <= 100 ? p : null;
  }

  function options() {
    const select = $("analystMatch");
    if (!select) return [];
    return Array.from(select.options)
      .filter((o) => o.value && !o.disabled)
      .map((o) => ({ id: o.value, name: (o.textContent || "").trim() || o.value }));
  }

  function hostMarkup() {
    return `
      <div class="miqmv-top">
        <div>
          <div class="miqmv-kicker">MATCHIQ · MODE MULTI-MATCH</div>
          <div class="miqmv-title">Analyse plusieurs rencontres</div>
          <div class="miqmv-muted">Choisis jusqu'à 8 matchs pour les analyser en une seule fois.</div>
        </div>
      </div>
      <div class="miqmv-voice" style="margin-top:13px">
        <label><input type="checkbox" id="miqmvVoiceToggle" checked> Voix automatique après l'analyse</label>
        <button type="button" class="miqmv-btn" id="miqmvUnlockVoice">Activer la voix</button>
      </div>
      <div class="miqmv-muted" style="margin-top:5px">
        Le premier clic sur « Activer la voix » autorise le navigateur à démarrer la lecture.
      </div>
      <div style="margin-top:15px">
        <input type="text" id="miqmvSearch" placeholder="Rechercher une équipe ou une rencontre…" autocomplete="off">
      </div>
      <div class="miqmv-actions">
        <button type="button" class="miqmv-btn" id="miqmvAddCurrent">Ajouter le match sélectionné</button>
        <button type="button" class="miqmv-btn" id="miqmvClear">Vider la sélection</button>
      </div>
      <div id="miqmvList" class="miqmv-options"></div>
      <div id="miqmvCount" class="miqmv-muted" style="margin-top:8px">0 match sélectionné</div>
      <div class="miqmv-actions">
        <button type="button" class="miqmv-btn primary" id="miqmvAnalyze">Analyser les matchs sélectionnés</button>
      </div>
      <div id="miqmvStatus" class="miqmv-status" role="status" aria-live="polite">
        Sélectionne une rencontre ou plusieurs matchs dans la liste.
      </div>
      <div id="miqmvResults" class="miqmv-results"></div>`;
  }

  function ensureHost() {
    if ($("miqMultiVoice")) return true;
    const select = $("analystMatch");
    if (!select || !select.parentElement) return false;
    const host = document.createElement("section");
    host.id = "miqMultiVoice";
    host.innerHTML = hostMarkup();
    select.insertAdjacentElement("afterend", host);
    return true;
  }

  function renderOptions() {
    const list = $("miqmvList");
    const search = $("miqmvSearch");
    if (!list || !search) return;
    const query = norm(search.value);
    const all = options();
    const filtered = all.filter((item) => norm(item.name).includes(query)).slice(0, 250);
    list.innerHTML = filtered.length ? filtered.map((item) => `
      <label class="miqmv-option">
        <input type="checkbox" data-miqmv-id="${esc(item.id)}"
          ${chosen.has(item.id) ? "checked" : ""} ${busy ? "disabled" : ""}>
        <span>${esc(item.name)}</span>
      </label>`).join("") :
      `<div class="miqmv-muted">Aucune rencontre trouvée. Vérifie le nom recherché ou la liste des matchs.</div>`;

    list.querySelectorAll("input[data-miqmv-id]").forEach((box) => {
      box.addEventListener("change", () => {
        const id = box.getAttribute("data-miqmv-id");
        if (box.checked) {
          if (chosen.size >= 8 && !chosen.has(id)) {
            box.checked = false;
            setStatus("Limite de 8 rencontres atteinte. Retire un match avant d'en ajouter un autre.");
            return;
          }
          chosen.add(id);
        } else {
          chosen.delete(id);
        }
        updateCount();
      });
    });
    updateCount();
  }

  function updateCount() {
    const count = $("miqmvCount");
    if (count) count.textContent = `${chosen.size} match${chosen.size > 1 ? "s" : ""} sélectionné${chosen.size > 1 ? "s" : ""} sur 8 maximum.`;
    const button = $("miqmvAnalyze");
    if (button) button.disabled = busy || chosen.size === 0;
  }

  function setStatus(message) {
    const status = $("miqmvStatus");
    if (status) status.textContent = message;
  }

  function unlockVoice() {
    if (!("speechSynthesis" in window) || !("SpeechSynthesisUtterance" in window)) {
      setStatus("La synthèse vocale n'est pas disponible dans ce navigateur.");
      return;
    }
    voiceEnabled = true;
    voiceUnlocked = true;
    const toggle = $("miqmvVoiceToggle");
    if (toggle) toggle.checked = true;
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance("La voix de MatchIQ est activée.");
    utterance.lang = "fr-FR";
    utterance.rate = 1;
    utterance.onerror = () => setStatus("La voix n'a pas pu démarrer. Vérifie les paramètres audio du navigateur.");
    window.speechSynthesis.speak(utterance);
    setStatus("Voix activée. La prochaine analyse sera lue automatiquement.");
  }

  function speak(text) {
    if (!voiceEnabled || !voiceUnlocked || !text || !("speechSynthesis" in window)) return;
    const clean = String(text)
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/!\[[^\]]*]\([^)]*\)/g, " ")
      .replace(/\[([^\]]+)]\([^)]*\)/g, "$1")
      .replace(/[`*_>#|]/g, " ")
      .replace(/https?:\/\/\S+/g, " ")
      .replace(/\s+/g, " ").trim().slice(0, 3800);
    if (!clean) return;

    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(clean);
    utterance.lang = "fr-FR";
    utterance.rate = 1;
    utterance.pitch = 1;
    const voices = window.speechSynthesis.getVoices();
    const frenchVoice = voices.find((v) => /^fr(-|_)/i.test(v.lang) && /premium|natural|google|microsoft/i.test(v.name))
      || voices.find((v) => /^fr(-|_)/i.test(v.lang));
    if (frenchVoice) utterance.voice = frenchVoice;
    utterance.onerror = (event) => {
      console.warn("[MatchIQ] Lecture vocale impossible :", event.error);
    };
    window.speechSynthesis.speak(utterance);
  }

  function scheduleSingleVoice() {
    if (!voiceEnabled || !voiceUnlocked) return;
    voicePending = true;
    clearTimeout(voiceTimer);
    clearTimeout(expiryTimer);
    expiryTimer = setTimeout(() => { voicePending = false; }, 15000);
  }

  function narrateCurrentReport() {
    if (!voicePending || !voiceEnabled || !voiceUnlocked) return;
    clearTimeout(voiceTimer);
    voiceTimer = setTimeout(() => {
      if (!voicePending) return;
      const report = $("reportOutput");
      const best = $("miqBestChoices");
      const reportText = (report?.innerText || report?.textContent || "").trim();
      const bestText = (best?.innerText || "").trim();
      if (reportText.length < 40) return;
      const matchName = $("analystMatch")?.selectedOptions?.[0]?.textContent?.trim() || latestSelection;
      const text = `Analyse de ${matchName}. ${reportText}. Synthèse des choix statistiques. ${bestText}`;
      voicePending = false;
      clearTimeout(expiryTimer);
      speak(text);
    }, 1800);
  }

  function outcomeFromName(value) {
    const s = norm(value);
    if (/\b(draw|tie|nul|match nul|empate|pareggio)\b/.test(s) || /(^|[\s/])x($|[\s/])/.test(s)) return "draw";
    if (/\b(away|visitor|exterieur|extérieur|victoire exterieure)\b/.test(s) || /(^|[\s/])2($|[\s/])/.test(s)) return "away";
    if (/\b(home|domicile|victoire domicile)\b/.test(s) || /(^|[\s/])1($|[\s/])/.test(s)) return "home";
    return null;
  }

  function probabilityTrees(payload) {
    const data = payload?.prediction || payload || {};
    const trees = [
      data.market_probabilities, payload?.market_probabilities,
      data.markets, payload?.markets
    ].filter((v) => v && typeof v === "object");
    const found = { home: null, draw: null, away: null };

    function store(name, value) {
      const outcome = outcomeFromName(name);
      const p = prob(value);
      if (outcome && p !== null && (found[outcome] === null || p > found[outcome])) {
        found[outcome] = p;
      }
    }

    function walk(node, path = "") {
      if (Array.isArray(node)) {
        node.forEach((item, i) => {
          if (item && typeof item === "object") {
            const label = item.outcome || item.selection || item.label || item.name;
            const direct = item.probability_pct ?? item.probability_percent ?? item.probability ?? item.prob ?? item.p;
            if (label && direct !== undefined) store(`${path} ${label}`, direct);
            walk(item, `${path} ${label || i}`);
          }
        });
        return;
      }
      if (!node || typeof node !== "object") return;
      for (const [key, value] of Object.entries(node)) {
        if (typeof value === "number" || typeof value === "string") {
          // Ignore percentages attached to fields that are not 1X2 outcomes.
          if (/home|domicile|away|visitor|exterieur|draw|nul|tie/i.test(key) ||
              /(^|[\s/])(?:1|x|2)($|[\s/])/i.test(`${path} ${key}`)) {
            store(`${path} ${key}`, value);
          }
        } else if (value && typeof value === "object") {
          const label = value.outcome || value.selection || value.label || value.name;
          const direct = value.probability_pct ?? value.probability_percent ?? value.probability ?? value.prob ?? value.p;
          if (label && direct !== undefined) store(`${path} ${label}`, direct);
          walk(value, `${path} ${key}`);
        }
      }
    }
    trees.forEach((tree) => walk(tree));
    return found;
  }

  function predictionSummary(payload, selectedName) {
    const data = payload?.prediction || payload || {};
    const model = data.model || payload?.model || data;
    const p = probabilityTrees(payload);
    const outcomes = [
      { key: "home", label: "Victoire domicile", probability: p.home },
      { key: "draw", label: "Match nul", probability: p.draw },
      { key: "away", label: "Victoire extérieur", probability: p.away }
    ].filter((x) => x.probability !== null).sort((a, b) => b.probability - a.probability);

    const xgHome = num(model.expected_goals_home ?? data.expected_goals_home);
    const xgAway = num(model.expected_goals_away ?? data.expected_goals_away);
    const status = String(model.status || data.status || "").toLowerCase();
    const uncalibrated = /non.?calib|baseline/.test(status);
    return {
      name: selectedName,
      outcomes, top: outcomes[0] || null,
      xgHome, xgAway, uncalibrated,
      modelStatus: status
    };
  }

  function renderResults(results) {
    const target = $("miqmvResults");
    if (!target) return;
    const successful = results.filter((r) => r.ok).map((r) => r.data);
    const failed = results.filter((r) => !r.ok);
    target.innerHTML = successful.map((r, i) => {
      const winner = r.top;
      const bar = winner
        ? `<div class="miqmv-number">${winner.probability.toLocaleString("fr-FR", { maximumFractionDigits: 1 })} %</div>
           <div class="miqmv-track"><span style="width:${Math.min(100, Math.max(0, winner.probability))}%"></span></div>
           <div class="miqmv-muted">Issue 1N2 la plus probable : ${esc(winner.label)}.</div>`
        : `<div class="miqmv-muted">Les probabilités 1N2 n'ont pas été reconnues dans la réponse de l'API.</div>`;
      const xg = r.xgHome !== null && r.xgAway !== null
        ? `Buts attendus : domicile ${r.xgHome.toFixed(2)} · extérieur ${r.xgAway.toFixed(2)}.`
        : "Indicateurs de buts attendus indisponibles.";
      const probs = r.outcomes.map((o) =>
        `<span style="display:inline-block;margin:5px 5px 0 0;padding:4px 7px;border:1px solid #e5cbd3;border-radius:999px;font-size:10px;background:#fff">${esc(o.label)} : ${o.probability.toLocaleString("fr-FR", { maximumFractionDigits: 1 })} %</span>`
      ).join("");
      return `<article class="miqmv-result">
        <div class="miqmv-result-title">${i + 1}. ${esc(r.name)}</div>
        <div style="margin-top:9px">${bar}</div>
        <div style="margin-top:6px">${probs}</div>
        <div class="miqmv-muted" style="margin-top:8px">${esc(xg)}</div>
        ${r.uncalibrated ? '<div class="miqmv-muted" style="margin-top:5px">Prudence : le modèle est signalé comme non calibré.</div>' : ""}
      </article>`;
    }).join("");

    if (failed.length) {
      target.innerHTML += `<div class="miqmv-status">${failed.length} rencontre(s) n'ont pas pu être analysées. Vérifie qu'elles possèdent un identifiant de prédiction et que l'API répond.</div>`;
    }
  }

  function buildMultiNarration(results) {
    const good = results.filter((r) => r.ok).map((r) => r.data);
    if (!good.length) return "Je n'ai pas pu obtenir les données de prédiction des matchs sélectionnés.";
    const sentences = good.map((r) => {
      if (!r.top) return `${r.name}. Les probabilités de résultat ne sont pas disponibles.`;
      let sentence = `${r.name}. L'issue la plus probable parmi les probabilités disponibles est ${r.top.label}, à ${r.top.probability.toFixed(1)} pour cent.`;
      if (r.xgHome !== null && r.xgAway !== null) {
        sentence += ` Les buts attendus affichés par le modèle sont de ${r.xgHome.toFixed(2)} à domicile et ${r.xgAway.toFixed(2)} à l'extérieur.`;
      }
      if (r.uncalibrated) sentence += " Attention, le modèle est indiqué comme non calibré.";
      return sentence;
    });
    const counts = { home: 0, draw: 0, away: 0 };
    good.forEach((r) => { if (r.top) counts[r.top.key]++; });
    sentences.push(`Lecture croisée : sur ${good.length} rencontre(s) analysée(s), les choix dominants se répartissent entre ${counts.home} victoire(s) à domicile, ${counts.draw} match(s) nul(s) et ${counts.away} victoire(s) à l'extérieur.`);
    sentences.push("Ces probabilités ne sont pas une garantie. Les marchés peuvent être corrélés et, sans cotes disponibles, je ne peux pas calculer la valeur d'un pari ni sa rentabilité.");
    return sentences.join(" ");
  }

  async function analyzeSelected() {
    if (busy) return;
    const ids = Array.from(chosen);
    const optionMap = new Map(options().map((o) => [o.id, o.name]));
    if (!ids.length) { setStatus("Ajoute au moins une rencontre à la sélection."); return; }
    if (ids.length > 8) { setStatus("Sélection limitée à 8 rencontres par lancement."); return; }

    busy = true;
    updateCount();
    renderOptions();
    $("miqmvResults").innerHTML = "";
    setStatus(`Analyse de ${ids.length} rencontre(s) en cours…`);

    const results = await Promise.all(ids.map(async (id) => {
      const name = optionMap.get(id) || id;
      try {
        const response = await fetch(`${apiBase}/api/predictions/pre-match/${encodeURIComponent(id)}`, {
          headers: { "Accept": "application/json" }
        });
        if (!response.ok) throw new Error(`API ${response.status}`);
        const json = await response.json();
        return { ok: true, data: predictionSummary(json, name) };
      } catch (error) {
        return { ok: false, name, error: String(error?.message || error) };
      }
    }));

    renderResults(results);
    const failed = results.filter((r) => !r.ok).length;
    const succeeded = results.length - failed;
    setStatus(`${succeeded} rencontre(s) analysée(s)${failed ? ` · ${failed} erreur(s)` : ""}. Les résultats sont affichés séparément, sans addition artificielle des probabilités.`);
    busy = false;
    updateCount();
    renderOptions();

    if (voiceEnabled && voiceUnlocked && succeeded) {
      speak(buildMultiNarration(results));
    }
  }

  function init() {
    if (!ensureHost()) return;
    const select = $("analystMatch");
    if (!select) return;

    $("miqmvSearch")?.addEventListener("input", renderOptions);
    $("miqmvAddCurrent")?.addEventListener("click", () => {
      if (!select.value) { setStatus("Sélectionne d'abord un match dans le sélecteur principal."); return; }
      if (chosen.size >= 8 && !chosen.has(select.value)) {
        setStatus("Limite de 8 rencontres atteinte. Retire un match avant d'en ajouter un autre.");
        return;
      }
      chosen.add(select.value);
      renderOptions();
      setStatus("Match ajouté à la sélection multiple.");
    });
    $("miqmvClear")?.addEventListener("click", () => {
      chosen.clear();
      renderOptions();
      setStatus("Sélection vidée.");
    });
    $("miqmvAnalyze")?.addEventListener("click", analyzeSelected);
    $("miqmvUnlockVoice")?.addEventListener("click", unlockVoice);
    $("miqmvVoiceToggle")?.addEventListener("change", (event) => {
      voiceEnabled = !!event.target.checked;
      if (!voiceEnabled && "speechSynthesis" in window) window.speechSynthesis.cancel();
      setStatus(voiceEnabled
        ? "Voix automatique activée. Le premier clic sur « Activer la voix » reste nécessaire si le navigateur la bloque."
        : "Voix automatique désactivée.");
    });

    select.addEventListener("change", () => {
      latestSelection = select.selectedOptions?.[0]?.textContent?.trim() || "";
      // Ajouter le match courant à la sélection multiple sans dépasser la limite.
      if (select.value && (chosen.has(select.value) || chosen.size < 8)) chosen.add(select.value);
      renderOptions();
      scheduleSingleVoice();
    });

    // Les options peuvent être chargées après le premier affichage.
    const optionObserver = new MutationObserver(() => renderOptions());
    optionObserver.observe(select, { childList: true, subtree: true });

    // La voix attend que le rapport existant ait réellement changé.
    const report = $("reportOutput");
    if (report) {
      const reportObserver = new MutationObserver(() => narrateCurrentReport());
      reportObserver.observe(report, { childList: true, subtree: true, characterData: true });
    }

    latestSelection = select.selectedOptions?.[0]?.textContent?.trim() || "";
    renderOptions();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
