/* MatchIQ 2.0 — page « Intelligence unifiée ».
 *
 * Affiche uniquement ce que l'API renvoie : mode réellement utilisé, XI de
 * référence vs XI probable, contributions, probabilités et libellés serveur,
 * journal live et fraîcheur des données. Aucune valeur n'est inventée côté
 * navigateur : un champ absent est affiché comme indisponible.
 */
(function () {
  "use strict";

  const MODE_LABELS = {
    individual_collective: "Individuel + collectif",
    collective_only: "Collectif uniquement",
    insufficient_data: "Données insuffisantes",
    abstain: "Données insuffisantes",
    unavailable: "Couche 2.0 indisponible",
  };

  const $ = (id) => document.getElementById(id);

  function esc(value) {
    return String(value === null || value === undefined ? "" : value).replace(
      /[&<>"']/g,
      (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
    );
  }

  function num(value, digits) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
    return Number(value).toFixed(digits === undefined ? 3 : digits);
  }

  function pct(value) {
    if (value === null || value === undefined) return "—";
    return (Number(value) * 100).toFixed(1) + " %";
  }

  function badge(mode) {
    const cls = mode === "individual_collective" ? "fresh" : mode === "collective_only" ? "warn" : "";
    return `<span class="tag ${cls}">${esc(MODE_LABELS[mode] || mode || "inconnu")}</span>`;
  }

  async function getJSON(url) {
    const response = await fetch(url, { headers: { Accept: "application/json" } });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = body && body.detail ? body.detail : "HTTP " + response.status;
      throw new Error(detail);
    }
    return body;
  }

  function renderKpis(coverage) {
    const box = $("unified-kpis");
    if (!box) return;
    const pi = (coverage && coverage.player_intelligence) || {};
    const ctx = (coverage && coverage.contexts) || {};
    const modes = ctx.modes || {};
    // Compteurs persistés fournis par le backend : aucune recomposition locale,
    // ni somme de sous-ensembles, ni zéro inventé. Une valeur absente s'affiche
    // « — » (inconnue) au lieu de laisser croire à une population nulle.
    const shown = (value) => (value == null ? "—" : value);
    const individual = shown(
      ctx.contexts_individual != null ? ctx.contexts_individual : modes.individual_collective
    );
    const collective = shown(
      ctx.contexts_collective != null ? ctx.contexts_collective : modes.collective_only
    );
    const insufficient = shown(
      ctx.contexts_insufficient != null ? ctx.contexts_insufficient : modes.insufficient_data
    );
    const total = shown(ctx.contexts);
    const cards = [
      ["Joueurs avec minutes", shown(pi.players_with_minutes), "≥ 1 ligne de statistiques datée"],
      ["Joueurs avec xG", shown(pi.players_with_xg), "Champ xG présent (FPL)"],
      ["Équipes avec effectif", shown(pi.teams_with_player_pool), "≥ 1 joueur rattaché à une équipe"],
      ["Contextes persistés · individuels", individual, "Fusion active (collectif + XI probable)"],
      ["Contextes persistés · collectifs", collective, "Données joueurs insuffisantes"],
      ["Contextes persistés · insuffisants", insufficient, "Historique collectif < 20 rencontres"],
      ["Total contextes persistés", total, "match_analysis_context (une ligne / rencontre)"],
    ];
    const stamp = ctx.latest_created_at
      ? `Dernière écriture de contexte : ${String(ctx.latest_created_at).slice(0, 16).replace("T", " ")} UTC. `
      : "Date de dernière écriture de contexte indisponible. ";
    box.innerHTML =
      cards
        .map(
          ([label, value, foot]) =>
            `<div class="card kpi"><div class="label">${esc(label)}</div>` +
            `<div class="value">${esc(value)}</div><div class="foot">${esc(foot)}</div></div>`
        )
        .join("") +
      `<div class="foot" style="grid-column:1/-1;padding:8px 4px">` +
      esc(
        stamp +
          (pi.players_rated != null
            ? `Profils notés (seuil de minutes atteint) : ${pi.players_rated}. `
            : "") +
          "Ces chiffres comptent les contextes enregistrés. L'analyse de fusion recalculée à la demande " +
          "(rapport player_fusion_evaluation.json) examine une autre population : elle n'est pas additionnée ici."
      ) +
      "</div>";
  }

  function renderProbabilities(payload) {
    const probs = payload.market_probabilities || {};
    const labels = payload.market_labels || {};
    const keys = Object.keys(probs);
    if (!keys.length) return '<div class="empty">Aucune probabilité renvoyée.</div>';
    const rows = keys
      .map((key) => {
        const label = labels[key] || key;
        const value = probs[key];
        return (
          "<tr><td>" +
          esc(label) +
          '<div class="tiny muted">' +
          esc(key) +
          "</div></td><td class=\"mono\">" +
          esc(pct(value)) +
          "</td><td>" +
          (value ? esc((1 / value).toFixed(2)) : "—") +
          "</td></tr>"
        );
      })
      .join("");
    return (
      '<div class="table-wrap"><table><thead><tr><th>Marché (libellé serveur)</th>' +
      "<th>Probabilité</th><th>Cote équitable</th></tr></thead><tbody>" +
      rows +
      "</tbody></table></div>"
    );
  }

  function renderXI(side, xi) {
    if (!xi) return "";
    const changes = (xi.changes || [])
      .map(
        (c) =>
          `<div class="list-row"><span>${esc(c.name || c.player_key)} <span class="tiny muted">${esc(
            c.direction === "out" ? "sortant" : "entrant"
          )}</span></span><span class="right">${num(c.contribution, 3)}</span></div>`
      )
      .join("");
    const players = (xi.xi_probable || [])
      .map(
        (p) =>
          `<div class="list-row clickable" data-player="${esc(p.player_key)}" role="button" tabindex="0"><span>${esc(
            p.name || p.player_key
          )}` +
          `<span class="tiny muted"> · ${esc(p.position || "poste ?")} · ${esc(
            p.minutes
          )} min · fiab. ${num(p.reliability, 2)}</span></span>` +
          `<span class="right">${num(p.contribution, 3)}<span class="tiny muted"> buts/90</span></span></div>`
      )
      .join("");
    return (
      `<div class="label" style="margin-top:12px">${esc(side)} · <span class="tag ${
        xi.identical_xi ? "" : "fresh"
      }">${xi.identical_xi ? "XI identique à la référence" : "XI modifié"}</span></div>` +
      `<div class="foot">XI ${xi.identical_xi ? "identique à la référence" : "différent de la référence"} · ` +
      `capacité ${num(xi.capacity_current, 3)} vs ${num(xi.capacity_reference, 3)} · ` +
      `Δ ${num(xi.delta_ratio, 4)} · fiabilité ${num(xi.reliability, 3)}</div>` +
      (changes ? `<div class="list" style="margin-top:8px">${changes}</div>` : "") +
      `<div class="list" style="margin-top:8px">${players}</div>`
    );
  }

  function renderAnalysis(payload) {
    const target = $("unified-result");
    if (!target) return;
    const ctx = payload.unified_context || {};
    const mode = ctx.mode || payload.model && payload.model.mode || "inconnu";
    const fusion = ctx.fusion || {};
    const expected = ctx.expected_goals || {};
    const notes = (ctx.notes || []).map((n) => `<li>${esc(n)}</li>`).join("");
    const deltas =
      `<div class="insight-row"><span>Δ attaque domicile</span><strong>${num(
        fusion.delta_attack_home,
        4
      )}</strong></div>` +
      `<div class="insight-row"><span>Δ attaque extérieur</span><strong>${num(
        fusion.delta_attack_away,
        4
      )}</strong></div>` +
      `<div class="insight-row"><span>Fusion active</span><strong>${
        fusion.active ? "oui" : "non"
      }</strong></div>` +
      `<div class="insight-row"><span>Motif</span><strong>${esc(fusion.reason || "—")}</strong></div>` +
      `<div class="insight-row"><span>Buts attendus</span><strong>${num(expected.home, 2)} – ${num(
        expected.away,
        2
      )}</strong></div>`;
    target.innerHTML =
      `<div class="panel-head"><div><h2>${esc(payload.match.home_team)} – ${esc(
        payload.match.away_team
      )}</h2><p>${esc(payload.match.competition)} · ${esc(
        String(payload.match.kickoff || "").slice(0, 16)
      )}</p></div><div>${badge(mode)}</div></div>` +
      `<div class="insight" style="margin-bottom:12px">${deltas}</div>` +
      renderProbabilities(payload) +
      (notes ? `<ul class="foot" style="margin-top:10px">${notes}</ul>` : "") +
      renderXI("Domicile", (fusion.xi || {}).home) +
      renderXI("Extérieur", (fusion.xi || {}).away);
  }

  function showProfile(playerKey) {
    const target = $("unified-player");
    if (!target) return;
    target.innerHTML = '<div class="empty">Chargement de la fiche joueur…</div>';
    getJSON("/api/v2/players/" + encodeURIComponent(playerKey) + "/profile")
      .then((p) => {
        const per = p.per90 || {};
        const win = p.windows || {};
        const windows = ["3", "5", "10"]
          .map((w) => {
            const entry = win[w];
            if (!entry) return `${w} m: —`;
            return `${w} m: ${num(entry.minutes, 0)} min, xG ${num(
              (entry.per90 || {}).xg,
              3
            )}, xA ${num((entry.per90 || {}).xa, 3)}`;
          })
          .join(" · ");
        target.innerHTML =
          `<div class="panel-head"><div><h2>${esc(p.display_name)}</h2><p>${esc(
            p.position_group || "poste inconnu"
          )} · ${esc(p.team_id || "équipe inconnue")} · ${esc(
            String(p.as_of || "").slice(0, 10)
          )}</p></div><button class="btn secondary mini" type="button" onclick="document.getElementById('unified-player').innerHTML=''">✕</button></div>` +
          `<div class="insight">` +
          `<div class="insight-row"><span>Minutes / matchs / titularisations</span><strong>${esc(
            p.minutes
          )} / ${esc(p.matches)} / ${esc(p.starts)}</strong></div>` +
          `<div class="insight-row"><span>Taux de titularisation</span><strong>${pct(
            p.start_rate
          )}</strong></div>` +
          `<div class="insight-row"><span>Contribution (buts/90)</span><strong>${num(
            p.contribution,
            3
          )}</strong></div>` +
          `<div class="insight-row"><span>xG / xA par 90</span><strong>${num(per.xg, 3)} / ${num(
            per.xa,
            3
          )}</strong></div>` +
          `<div class="insight-row"><span>Tacles / clean sheets par 90</span><strong>${num(
            per.tackles,
            2
          )} / ${num(per.clean_sheets, 2)}</strong></div>` +
          `<div class="insight-row"><span>Note de poste (percentile)</span><strong>${num(
            p.rating,
            1
          )}</strong></div>` +
          `<div class="insight-row"><span>Fiabilité / incertitude</span><strong>${num(
            p.reliability,
            2
          )} / ${num(p.uncertainty, 2)}</strong></div>` +
          `<div class="insight-row"><span>Fenêtres récentes</span><strong>${esc(windows)}</strong></div>` +
          `</div>`;
      })
      .catch((error) => {
        target.innerHTML = `<div class="notice error">${esc(error.message)}</div>`;
      });
  }

  function renderSquad(data) {
    const target = $("unified-squad");
    if (!target) return;
    const xi = data.xi || {};
    target.innerHTML =
      `<div class="foot">${esc(data.players.length)} joueur(s) rattaché(s) · ` +
      `XI ${xi.identical_xi ? "identique à la référence" : "modifié"} · Δ ${num(
        xi.delta_ratio,
        4
      )} · cliquer un joueur pour sa fiche</div>` +
      renderXI("XI probable", xi);
  }

  function bindSquadClicks() {
    const target = $("unified-squad");
    if (!target || target.dataset.bound === "1") return;
    target.dataset.bound = "1";
    target.addEventListener("click", (event) => {
      const row = event.target.closest("[data-player]");
      if (row) showProfile(row.dataset.player);
    });
  }

  async function analyzeSelected() {
    const select = $("unified-match");
    const target = $("unified-result");
    if (!select || !select.value) return;
    target.innerHTML = '<div class="empty">Analyse en cours…</div>';
    try {
      const payload = await getJSON("/api/predictions/pre-match/" + encodeURIComponent(select.value));
      renderAnalysis(payload);
    } catch (error) {
      target.innerHTML = `<div class="notice error">${esc(error.message)}</div>`;
    }
  }

  async function loadSquad() {
    const select = $("unified-team");
    if (!select || !select.value) return;
    const target = $("unified-squad");
    target.innerHTML = '<div class="empty">Chargement de l\'effectif…</div>';
    try {
      renderSquad(await getJSON("/api/v2/teams/" + encodeURIComponent(select.value) + "/squad"));
      bindSquadClicks();
    } catch (error) {
      target.innerHTML = `<div class="notice error">${esc(error.message)}</div>`;
    }
  }

  async function loadJournal() {
    const target = $("unified-journal");
    if (!target) return;
    try {
      const data = await getJSON("/api/v2/journal?limit=25");
      const s = data.summary || {};
      const rows = (data.predictions || [])
        .slice(0, 10)
        .map(
          (p) =>
            `<div class="list-row"><span>${esc(p.label || p.market)}<span class="tiny muted"> · ${esc(
              p.home_team
            )} – ${esc(p.away_team)}</span></span><span class="right">${pct(
              p.probability_raw
            )}<span class="tiny muted"> ${p.settled === null ? "en attente" : p.settled ? "gagné" : "perdu"}</span></span></div>`
        )
        .join("");
      target.innerHTML =
        `<div class="foot">${esc(s.predictions || 0)} prédiction(s) live · ${esc(
          s.settled || 0
        )} réglée(s) · exactitude ${s.accuracy === null ? "—" : pct(s.accuracy)}</div>` +
        (rows || '<div class="empty">Aucune prédiction live enregistrée.</div>');
    } catch (error) {
      target.innerHTML = `<div class="notice error">${esc(error.message)}</div>`;
    }
  }

  async function loadRefresh() {
    const target = $("unified-refresh");
    if (!target) return;
    try {
      const data = await getJSON("/api/v2/refresh/status");
      const rows = ["results", "player_stats", "player_profiles"]
        .map((job) => {
          const entry = data[job] || {};
          return (
            `<div class="list-row"><span>${esc(job)}</span><span class="right">${
              entry.stale ? "<span class='amber'>périmé</span>" : "<span class='green'>à jour</span>"
            }<span class="tiny muted"> ${esc(entry.age_hours === null ? "jamais" : entry.age_hours + " h")}</span></span></div>`
          );
        })
        .join("");
      target.innerHTML = rows;
    } catch (error) {
      target.innerHTML = `<div class="notice error">${esc(error.message)}</div>`;
    }
  }

  async function load() {
    if (!$("page-unified")) return;
    try {
      const [coverage, teams, matches] = await Promise.all([
        getJSON("/api/v2/coverage"),
        getJSON("/api/v2/teams"),
        getJSON("/api/v2/matches/upcoming?limit=25"),
      ]);
      renderKpis(coverage);
      const teamSelect = $("unified-team");
      if (teamSelect && !teamSelect.options.length) {
        teamSelect.innerHTML = (teams.teams || [])
          .map(
            (t) =>
              `<option value="${esc(t.team_id)}">${esc(t.name)} (${esc(t.players)} joueurs)</option>`
          )
          .join("");
        teamSelect.addEventListener("change", loadSquad);
        if (teamSelect.value) loadSquad();
      }
      const matchSelect = $("unified-match");
      if (matchSelect && !matchSelect.options.length) {
        matchSelect.innerHTML = (matches.matches || [])
          .map(
            (m) =>
              `<option value="${esc(m.id)}">${esc(m.home_team)} – ${esc(m.away_team)} · ${esc(
                String(m.kickoff).slice(0, 16)
              )}</option>`
          )
          .join("");
      }
    } catch (error) {
      const box = $("unified-kpis");
      if (box) box.innerHTML = `<div class="notice error">${esc(error.message)}</div>`;
    }
    loadJournal();
    loadRefresh();
  }

  document.addEventListener("DOMContentLoaded", () => {
    const button = $("unified-analyze");
    if (button) button.addEventListener("click", analyzeSelected);
  });

  window.MatchIQUnified = { load };
})();
