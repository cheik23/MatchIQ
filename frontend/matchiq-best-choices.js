/* MATCHIQ_BEST_CHOICES_V1 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const apiBase = String(window.MIQ_API_BASE || window.location.origin)
    .replace(/\/+$/, "").replace(/\/api$/, "");
  let requestNumber = 0;

  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);

  const number = (v) => {
    if (typeof v === "number" && Number.isFinite(v)) return v;
    if (typeof v === "string" && v.trim() !== "" && Number.isFinite(Number(v))) {
      return Number(v);
    }
    return null;
  };

  const pct = (v) => {
    const n = number(v);
    if (n === null || n < 0) return null;
    const result = n <= 1 ? n * 100 : n;
    return result <= 100 ? result : null;
  };

  const normal = (s) => String(s ?? "")
    .normalize("NFD").replace(/[\u0300-\u036f]/g, "")
    .toLowerCase().replace(/[_-]+/g, " ").replace(/\s+/g, " ").trim();

  function getProbability(obj) {
    if (!obj || typeof obj !== "object") return null;
    for (const key of ["probability_pct", "probability_percent", "probability", "prob", "p"]) {
      const value = pct(obj[key]);
      if (value !== null) return value;
    }
    return null;
  }

  function collectProbabilities(source) {
    const found = [];
    const seen = new Set();

    function walk(node, path) {
      if (Array.isArray(node)) {
        node.forEach((item, i) => {
          const label = item && typeof item === "object"
            ? (item.market || item.name || item.label || item.selection || item.outcome || i)
            : i;
          walk(item, path.concat(String(label)));
        });
        return;
      }
      if (!node || typeof node !== "object") {
        const p = pct(node);
        if (p !== null && path.length) {
          const key = path.join(" / ") + "|" + p;
          if (!seen.has(key)) {
            seen.add(key);
            found.push({ path: path.join(" / "), probability: p });
          }
        }
        return;
      }

      const namedProbability = getProbability(node);
      const explicitName = node.market || node.name || node.label ||
        node.selection || node.outcome;
      if (explicitName && namedProbability !== null) {
        const key = String(explicitName) + "|" + namedProbability;
        if (!seen.has(key)) {
          seen.add(key);
          found.push({
            path: path.concat(String(explicitName)).join(" / "),
            probability: namedProbability
          });
        }
      }

      for (const [key, value] of Object.entries(node)) {
        if (["market", "name", "label", "selection", "outcome",
             "description", "source", "status"].includes(key.toLowerCase())) continue;
        if (["probability", "probability_pct", "probability_percent", "prob", "p"].includes(key.toLowerCase())) {
          if (namedProbability !== null) continue;
        }
        walk(value, path.concat(key));
      }
    }

    walk(source, []);
    return found;
  }

  // MATCHIQ_MARKET_KEYS_V2
  // Une clé de marché porte son propre seuil : `over_0_5` signifie « plus de
  // 0,5 but ». Aucun seuil par défaut n'est autorisé (le bug historique
  // affichait `over_0_5` comme « Plus de 2,5 buts »).
  function thresholdFromText(value) {
    const s = String(value ?? "")
      .toLowerCase()
      .replace(/(\d)[_ ](\d)/g, "$1.$2")
      .replace(/,/g, ".");
    const numeric = s.match(/(\d+(?:\.\d+)?)/);
    return numeric ? numeric[1] : null;
  }

  function classifyFromKey(key) {
    const s = normal(String(key ?? "").replace(/_/g, " "));
    const m = s.match(/\b(over|under|plus de|moins de)\s*(\d+)\s*(\d+)\b/);
    if (!m) return null;
    const threshold = `${m[2]}.${m[3]}`;
    const under = /under|moins de/.test(m[1]);
    return {
      category: "goals",
      label: (under ? "Moins de " : "Plus de ") + threshold.replace(".", ",") + " buts",
      short: (under ? "Under " : "Over ") + threshold,
      threshold
    };
  }

  function classify(path, probability) {
    const s = normal(path);
    const fromKey = classifyFromKey(path);
    if (fromKey) return fromKey;
    const score = s.match(/(\d+(?:[.,]\d+)?)[ ]*(?:goals?|buts?)/);
    const num = s.match(/(?:over|under|plus de|moins de)[ /_-]*(\d+(?:[.,]\d+)?)/);
    const threshold = score ? score[1].replace(",", ".") :
      (num ? num[1].replace(",", ".") : null);

    if (/\b(btts|both teams to score|les deux equipes|both score)\b/.test(s)) {
      const negative = /\b(no|non|false|under|not|neither)\b/.test(s);
      return {
        category: "btts",
        label: negative ? "Les deux équipes ne marquent pas" : "Les deux équipes marquent",
        short: negative ? "BTTS — Non" : "BTTS — Oui"
      };
    }

    if (/\b(over|under|plus de|moins de|total goals|total buts|o\/u)\b/.test(s)) {
      // Sans seuil explicite, le marché est refusé : mieux vaut ne rien
      // afficher que d'inventer « 2,5 ».
      if (!threshold) return null;
      const under = /\b(under|moins de|u)\b/.test(s);
      const t = threshold.replace(".", ",");
      return {
        category: "goals",
        label: (under ? "Moins de " : "Plus de ") + t + " buts",
        short: (under ? "Under " : "Over ") + threshold,
        threshold
      };
    }

    if (/\b(double chance|home or draw|draw or away|1x|x2|12)\b/.test(s)) {
      let label = "Double chance";
      if (/\b1x\b|home or draw|domicile ou nul/.test(s)) label = "Double chance 1X";
      else if (/\bx2\b|draw or away|nul ou exterieur/.test(s)) label = "Double chance X2";
      else if (/\b12\b|home or away|domicile ou exterieur/.test(s)) label = "Double chance 12";
      return { category: "result", label, short: label };
    }

    if (/\b(draw|tie|nul|match nul)\b/.test(s)) {
      return { category: "result", label: "Match nul", short: "Nul" };
    }

    if (/\b(home|domicile|home win|victoire domicile)\b/.test(s) &&
        (/\b(win|victory|victoire|1x2|result|outcome|probability)\b/.test(s) ||
         /(?:^|[ /])home(?:$|[ /])/.test(s))) {
      return { category: "result", label: "Victoire à domicile", short: "Domicile" };
    }

    if (/\b(away|visitor|exterieur|extérieur|away win|victoire exterieure)\b/.test(s) &&
        (/\b(win|victory|victoire|1x2|result|outcome|probability)\b/.test(s) ||
         /(?:^|[ /])away(?:$|[ /])/.test(s))) {
      return { category: "result", label: "Victoire à l'extérieur", short: "Extérieur" };
    }

    return null;
  }

  function getScorelines(payload, data) {
    const source = data.scorelines || payload.scorelines || [];
    const rows = [];
    const add = (label, item) => {
      let home = null, away = null, p = null, score = "";
      if (typeof label === "string") {
        const m = label.match(/(\d+)\s*[-:–]\s*(\d+)/);
        if (m) { home = Number(m[1]); away = Number(m[2]); score = `${home}–${away}`; }
      }
      if (item && typeof item === "object") {
        home = number(item.home_goals ?? item.goals_home ?? item.home_score ?? item.home);
        away = number(item.away_goals ?? item.goals_away ?? item.away_score ?? item.away);
        p = getProbability(item);
        if (item.score && typeof item.score === "string") {
          const m = item.score.match(/(\d+)\s*[-:–]\s*(\d+)/);
          if (m) { home = Number(m[1]); away = Number(m[2]); }
        }
        if (home !== null && away !== null) score = `${home}–${away}`;
      } else {
        p = pct(item);
      }
      if (home !== null && away !== null && score) {
        rows.push({ home, away, score, probability: p });
      }
    };

    if (Array.isArray(source)) source.forEach((item) => add(item?.score || item?.label || "", item));
    else if (source && typeof source === "object") {
      Object.entries(source).forEach(([label, item]) => add(label, item));
    }
    return rows.sort((a, b) => (b.probability ?? -1) - (a.probability ?? -1)).slice(0, 5);
  }

  function outcomeOfScore(s) {
    if (s.home > s.away) return "home";
    if (s.home < s.away) return "away";
    return "draw";
  }

  function outcomeOfLabel(label) {
    const s = normal(label);
    if (/domicile|home/.test(s)) return "home";
    if (/exterieur|away/.test(s)) return "away";
    if (/nul/.test(s)) return "draw";
    return "";
  }

  function marketData(payload) {
    const data = payload.prediction || payload;
    const sources = [];
    if (data.market_probabilities) sources.push(...collectProbabilities(data.market_probabilities));
    if (payload.market_probabilities && payload.market_probabilities !== data.market_probabilities) {
      sources.push(...collectProbabilities(payload.market_probabilities));
    }
    if (Array.isArray(data.markets) || (data.markets && typeof data.markets === "object")) {
      sources.push(...collectProbabilities(data.markets));
    }
    if (Array.isArray(payload.markets) || (payload.markets && typeof payload.markets === "object")) {
      sources.push(...collectProbabilities(payload.markets));
    }

    const seen = new Set();
    // Libellés fournis par le serveur : source de vérité, jamais réinterprétés.
    const serverLabels = new Map();
    const addServerMarket = (entry) => {
      if (!entry || typeof entry !== "object") return;
      const key = entry.market || entry.key || entry.id;
      const p = getProbability(entry);
      if (!key || p === null) return;
      const type = classify(key, p);
      if (!type) return;
      serverLabels.set(String(key), entry.label || type.label);
    };
    [data.markets, payload.markets].forEach((list) => {
      if (Array.isArray(list)) list.forEach(addServerMarket);
    });

    return sources.map((item) => {
      const type = classify(item.path, item.probability);
      if (!type) return null;
      const key = String(item.path).split(" / ").pop();
      const serverLabel = serverLabels.get(key);
      return {
        ...type,
        label: serverLabel || type.label,
        probability: item.probability,
        raw: item.path
      };
    }).filter((item) => {
      if (!item) return false;
      const key = item.category + "|" + item.label;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }

  function getStatus(data, payload) {
    return String(data?.model?.status || data?.status ||
      payload?.model?.status || payload?.status || "").toLowerCase();
  }

  function renderPanel(state, payload = null, error = "") {
    const panel = $("miqBestChoices");
    if (!panel) return;
    const select = $("analystMatch");
    const matchName = select?.selectedOptions?.[0]?.textContent?.trim() || "Match sélectionné";

    if (state === "loading") {
      panel.innerHTML = `<div class="miq-kicker">MATCHIQ · ANALYSE CROISÉE</div>
        <div class="miq-title">Meilleurs choix IA</div>
        <div class="miq-status">Lecture des probabilités, des marchés et des scénarios disponibles…</div>`;
      return;
    }

    if (state === "error") {
      panel.innerHTML = `<div class="miq-kicker">MATCHIQ · ANALYSE CROISÉE</div>
        <div class="miq-title">Meilleurs choix IA</div>
        <div class="miq-subtitle">${esc(matchName)}</div>
        <div class="miq-status">${esc(error || "Les données de prédiction sont indisponibles.")}</div>
        <button type="button" class="miq-refresh" id="miqRetry">Réessayer</button>`;
      $("miqRetry")?.addEventListener("click", refresh);
      return;
    }

    if (state === "empty") {
      panel.innerHTML = `<div class="miq-kicker">MATCHIQ · ANALYSE CROISÉE</div>
        <div class="miq-title">Meilleurs choix IA</div>
        <div class="miq-subtitle">Sélectionne une rencontre pour comparer les propositions.</div>
        <div class="miq-status">En attente d'un match.</div>`;
      return;
    }

    const data = payload.prediction || payload;
    const markets = marketData(payload);
    const scorelines = getScorelines(payload, data);
    const modelStatus = getStatus(data, payload);
    const baseline = /non.?calib|baseline/.test(modelStatus);

    // Ne garder qu'une proposition par famille pour éviter de surcompter
    // des marchés redondants comme victoire domicile et double chance 1X.
    const bestByCategory = new Map();
    markets.forEach((m) => {
      const old = bestByCategory.get(m.category);
      if (!old || m.probability > old.probability) bestByCategory.set(m.category, m);
    });

    // MATCHIQ_RANKING_V2 : une probabilité de 90 % n'est pas un « meilleur
    // choix », c'est une quasi-certitude sans valeur informative. On écarte
    // les marchés saturés et on privilégie la probabilité informative.
    const INFORMATIVE_MAX = 85;
    const informative = [...bestByCategory.values()]
      .filter((m) => m.probability <= INFORMATIVE_MAX);
    const picks = (informative.length ? informative : [])
      .sort((a, b) => b.probability - a.probability)
      .slice(0, 4);

    const bestResult = picks.find((p) => p.category === "result");
    const topScore = scorelines[0];
    let resultCross = "Pas de scénario de score exploitable pour confirmer le résultat.";
    let resultAligned = false;
    if (bestResult && topScore) {
      const pickOutcome = outcomeOfLabel(bestResult.label);
      const scoreOutcome = outcomeOfScore(topScore);
      if (pickOutcome && pickOutcome === scoreOutcome) {
        resultAligned = true;
        resultCross = `Le score probable ${topScore.score} va dans le même sens que « ${bestResult.label} ».`;
      } else if (pickOutcome) {
        resultCross = `Le score probable ${topScore.score} ne confirme pas clairement « ${bestResult.label} ».`;
      }
    }

    const goalPick = picks.find((p) => p.category === "goals");
    let goalsCross = "Pas assez de données de total de buts pour un croisement.";
    if (goalPick && topScore) {
      const match = normal(goalPick.label).match(/(plus|moins) de ([\d,\.]+)/);
      if (match) {
        const threshold = Number(match[2].replace(",", "."));
        const total = topScore.home + topScore.away;
        const expectedDirection = match[1] === "plus" ? total > threshold : total < threshold;
        goalsCross = expectedDirection
          ? `Le score probable ${topScore.score} est cohérent avec « ${goalPick.label} ».`
          : `Le score probable ${topScore.score} ne confirme pas « ${goalPick.label} ».`;
      }
    }

    const cards = picks.length ? picks.map((p, i) => `
      <div class="miq-pick">
        <div class="miq-pick-head">
          <div class="miq-pick-name">${esc(p.label)}</div>
          <div class="miq-rank">CHOIX ${i + 1}</div>
        </div>
        <div class="miq-prob">${p.probability.toLocaleString("fr-FR", {maximumFractionDigits: 1})} %</div>
        <div class="miq-track"><span style="width:${Math.max(0, Math.min(100, p.probability))}%"></span></div>
        <div class="miq-detail">Probabilité estimée par le modèle, pas une garantie.</div>
      </div>`).join("") :
      `<div class="miq-status">Aucune probabilité de marché reconnue dans la réponse de l'API. Aucun choix ne sera inventé.</div>`;

    const scoresHtml = scorelines.length
      ? scorelines.slice(0, 3).map((s) => `<span class="miq-chip">
          ${esc(s.score)}${s.probability !== null ? " · " + s.probability.toLocaleString("fr-FR", {maximumFractionDigits: 1}) + " %" : ""}
        </span>`).join("")
      : `<div class="miq-detail">L'API ne fournit pas de scénarios de score exploitables.</div>`;

    const chips = picks.map((p) => `<span class="miq-chip">${esc(p.short)} · ${p.probability.toLocaleString("fr-FR", {maximumFractionDigits: 1})} %</span>`).join("");

    let statusHtml = baseline
      ? "Prudence renforcée : le modèle est signalé comme non calibré. Le classement des propositions ne constitue pas une mesure fiable de rentabilité."
      : "Les probabilités sont des estimations du modèle. Le niveau de confiance doit être validé sur des résultats historiques hors échantillon.";
    if (picks.length >= 2 && resultAligned) statusHtml += " Un scénario de score concorde avec le choix de résultat ; cette concordance reste indicative.";

    panel.innerHTML = `
      <div class="miq-kicker">MATCHIQ · ANALYSE CROISÉE</div>
      <div class="miq-title">Meilleurs choix IA</div>
      <div class="miq-subtitle">${esc(matchName)}<br>Propositions statistiques classées par probabilité disponible.</div>
      ${cards}
      <div class="miq-section">Croisement des indicateurs</div>
      <div class="miq-detail" style="margin-top:8px">${esc(resultCross)}</div>
      <div class="miq-detail" style="margin-top:7px">${esc(goalsCross)}</div>
      ${chips ? `<div style="margin-top:8px">${chips}</div>` : ""}
      <div class="miq-section">Scénarios de score disponibles</div>
      <div>${scoresHtml}</div>
      <div class="miq-status">${esc(statusHtml)}</div>
      <button type="button" class="miq-refresh" id="miqRetry">Actualiser l'analyse</button>
      <div class="miq-fineprint">
        Les marchés sont souvent corrélés : leur convergence n'est pas une preuve indépendante.
        Sans cotes réelles, aucune valeur de pari ni rentabilité ne peut être calculée.
        Les données absentes ne sont pas remplacées par des hypothèses.
      </div>`;

    $("miqRetry")?.addEventListener("click", refresh);
  }

  function ensureLayout() {
    const report = $("reportOutput");
    if (!report) return false;

    let grid = $("miqAnalysisGrid");
    if (!grid) {
      const parent = report.parentElement;
      if (!parent) return false;
      grid = document.createElement("div");
      grid.id = "miqAnalysisGrid";
      const reportCol = document.createElement("div");
      reportCol.id = "miqReportColumn";
      const panel = document.createElement("aside");
      panel.id = "miqBestChoices";
      panel.setAttribute("aria-live", "polite");
      parent.insertBefore(grid, report);
      grid.append(reportCol, panel);
      reportCol.appendChild(report);
    }
    if (!$("miqBestChoices")) {
      const panel = document.createElement("aside");
      panel.id = "miqBestChoices";
      panel.setAttribute("aria-live", "polite");
      grid.appendChild(panel);
    }
    return true;
  }

  async function refresh() {
    const select = $("analystMatch");
    const matchId = select?.value;
    const sequence = ++requestNumber;

    if (!ensureLayout()) return;
    if (!matchId) {
      renderPanel("empty");
      return;
    }

    renderPanel("loading");
    try {
      const url = `${apiBase}/api/predictions/pre-match/${encodeURIComponent(matchId)}`;
      const response = await fetch(url, { headers: { "Accept": "application/json" } });
      if (!response.ok) throw new Error(`API ${response.status} : prédiction indisponible.`);
      const payload = await response.json();
      if (sequence !== requestNumber) return;
      if (!payload || typeof payload !== "object") throw new Error("Réponse de prédiction illisible.");
      renderPanel("ready", payload);
    } catch (e) {
      if (sequence !== requestNumber) return;
      renderPanel("error", null,
        `${e.message || "Erreur de connexion."} Vérifie que l'API MatchIQ tourne bien sur le port 8001.`);
    }
  }

  function init() {
    if (!ensureLayout()) {
      console.warn("[MatchIQ] reportOutput introuvable : panneau non activé.");
      return;
    }
    const select = $("analystMatch");
    if (select) select.addEventListener("change", () => { refresh(); });
    renderPanel("empty");
    if (select?.value) setTimeout(refresh, 400);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
