/* MatchIQ 3.2 — Betting Intelligence : verdicts expliqués, jamais classés par probabilité. */
(function () {
  'use strict';

  const state = {loading: false, loaded: false};
  const MARKET_LABELS = {
    home_win: '1 — Domicile', draw: 'X — Nul', away_win: '2 — Extérieur',
    over_1_5: 'Plus de 1,5 but', over_2_5: 'Plus de 2,5 buts',
    btts_yes: 'Les deux marquent',
  };
  const SIDE_BY_MARKET = {home_win: 'home', draw: 'draw', away_win: 'away'};
  const VERDICT_LABELS = {
    value_candidate: 'VALUE CANDIDATE', value_unconfirmed: 'VALUE UNCONFIRMED',
    value: 'VALUE CANDIDATE', watch: 'WATCH', no_value: 'NO VALUE',
    no_odds: 'NO ODDS', stale_odds: 'STALE ODDS', avoid: 'AVOID', no_bet: 'NO BET',
  };
  const REASON_LABELS = {
    au_moins_un_marche_a_valeur_confirmee: 'Au moins un marché calibré avec cote fraîche',
    cotes_bookmakers_melanges: 'Cotes issues de plusieurs books : marge par issue, pas de marché recomposé',
    ecart_positif_non_confirme: 'Écart positif mais calibration non validée',
    aucune_esperance_suffisante: 'Aucune espérance suffisante',
    aucune_cote_pour_aucun_marche: 'Aucune cote pour aucun marché',
    donnees_insuffisantes: 'Données insuffisantes : abstention',
    aucun_marche_exploitable: 'Aucun marché exploitable',
    cotes_missing: 'Cotes absentes', cotes_stale: 'Cotes périmées', cotes_incomplete: 'Cotes incomplètes',
    cote_absente: 'Cote absente', calibration_non_validee: 'Calibration non validée',
    verification_humaine_requise: 'Vérification humaine requise',
    esperance_insuffisante: 'Espérance insuffisante', probabilite_trop_faible: 'Probabilité trop faible',
    modele_calibre_hors_echantillon: 'Modèle calibré hors échantillon',
  };
  const MODE_LABELS = {
    individual_collective: 'Individuel + collectif', collective_only: 'Collectif seul',
    insufficient_data: 'Données insuffisantes', abstain: 'Abstention',
  };

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }
  function apiBase() {
    try { return typeof API_BASE !== 'undefined' ? API_BASE : ''; } catch (_) { return ''; }
  }
  function formatKickoff(value) {
    if (!value) return 'Horaire inconnu';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return esc(value);
    return new Intl.DateTimeFormat('fr-FR', {
      timeZone: 'Europe/Paris', weekday: 'short', day: '2-digit', month: 'short',
      hour: '2-digit', minute: '2-digit',
    }).format(date) + ' (Paris)';
  }
  function pct(value, digits = 1) {
    return value == null ? '—' : (Number(value) * 100).toFixed(digits) + ' %';
  }
  function num(value, digits = 2) {
    return value == null ? '—' : Number(value).toFixed(digits);
  }
  function verdictClass(value) {
    if (value === 'value_candidate' || value === 'value') return 'value';
    if (value === 'watch' || value === 'value_unconfirmed') return 'watch';
    if (value === 'avoid' || value === 'no_bet') return 'avoid';
    return 'no';
  }
  function verdictLabel(value) { return VERDICT_LABELS[value] || String(value || 'INCONNU').toUpperCase(); }
  function reasonLabel(value) { return REASON_LABELS[value] || String(value || '').replace(/_/g, ' '); }

  function badge(label, klass) {
    return `<span class="bi-badge ${klass || ''}">${esc(label)}</span>`;
  }

  function renderMarkets(decision) {
    const odds = decision.odds || {};
    const bookmakers = odds.bookmakers || {};
    const rows = (decision.markets || []).map(market => {
      const side = SIDE_BY_MARKET[market.market];
      const bookmaker = side ? bookmakers[side] : null;
      const fair = market.market_probability;
      const gross = market.implied_probability_gross;
      return `<tr>
        <td>${esc(MARKET_LABELS[market.market] || market.label || market.market)}</td>
        <td class="num">${pct(market.model_probability)}</td>
        <td class="num">${market.real_odds == null ? '—' : num(market.real_odds, 3)}</td>
        <td class="num">${market.bookmaker_margin == null ? '—' : num(market.bookmaker_margin * 100, 2) + ' %'}</td>
        <td>${bookmaker ? esc(bookmaker) : '—'}</td>
        <td class="num">${pct(gross)}</td>
        <td class="num">${pct(fair)}</td>
        <td class="num">${market.edge_gross_percent == null ? '—' : (market.edge_gross_percent > 0 ? '+' : '') + num(market.edge_gross_percent, 2) + ' pt'}</td>
        <td class="num">${market.edge_fair_percent == null ? '—' : (market.edge_fair_percent > 0 ? '+' : '') + num(market.edge_fair_percent, 2) + ' pt'}</td>
        <td class="num">${market.expected_value_per_unit == null ? '—' : (market.expected_value_per_unit > 0 ? '+' : '') + pct(market.expected_value_per_unit)}</td>
        <td><span class="bi-decision ${verdictClass(market.decision)}">${esc(verdictLabel(market.decision))}</span></td>
      </tr>`;
    }).join('');
    return `<div class="table-wrap" style="border:0"><table class="bi-table" data-testid="bi-market-table">
      <thead><tr><th>Marché</th><th>Modèle</th><th>Cote</th><th>Marge</th><th>Bookmaker</th><th>Implicite brute</th><th>Sans marge</th><th>Edge brut</th><th>Edge sans marge</th><th>EV</th><th>Verdict</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="11">Aucun marché calculé.</td></tr>'}</tbody></table></div>`;
  }

  function renderAvailability(decision) {
    const availability = decision.availability || {};
    const events = availability.events || [];
    const rows = events.slice(0, 8).map(item => `<div class="bi-availability-row">
      <span>${esc(item.display_name || item.player_key)}</span>
      <span>${esc(item.side === 'home' ? 'Domicile' : 'Extérieur')} · ${esc(item.status)} · ${esc(item.confidence || '')}</span>
      <span class="muted">${esc(item.source || '')} · observé ${esc(item.observed_at || '—')} · valide ${esc(item.start_date || '—')} → ${esc(item.end_date || item.start_date || '—')}</span>
    </div>`).join('');
    if (!availability.count) return '<div class="bi-meta">Absences : aucune information sourcée avant l’analyse.</div>';
    return `<details class="bi-availability"><summary>Absences prises en compte : ${availability.count} (${availability.confirmed || 0} confirmées, ${availability.uncertain || 0} incertaines)</summary>
      <div class="bi-meta">Analyse ${esc(availability.as_of || '—')} · match ${esc(availability.match_date || '—')} · coupure stricte : informations observées jusqu’à cette analyse uniquement.</div>${rows}</details>`;
  }

  function renderCard(decision) {
    const verdict = decision.verdict || {};
    const status = verdict.verdict || 'avoid';
    const odds = decision.odds || {};
    const calibration = decision.calibration || {};
    const mode = (decision.model || {}).mode;
    const oddsBadge = odds.status === 'stale'
      ? badge('STALE ODDS', 'stale')
      : (odds.fresh ? badge('COTES FRAÎCHES', 'ok') : badge('NO ODDS', 'stale'));
    const reasons = (verdict.reasons || []).map(reason => `<span class="bi-reason">${esc(reasonLabel(reason))}</span>`).join('');
    return `<article class="bi-card" data-verdict="${esc(status)}" data-testid="bi-card">
      <div class="bi-head"><div><div class="bi-match">${esc(decision.match.home_team)} <span class="muted">vs</span> ${esc(decision.match.away_team)}</div>
        <div class="bi-meta">${esc(decision.match.competition || 'Compétition inconnue')} · ${formatKickoff(decision.match.kickoff)}</div></div>
        <span class="bi-badge ${verdictClass(status)}">${esc(verdictLabel(status))}</span></div>
      <div class="bi-badges">${badge(MODE_LABELS[mode] || mode || 'MODE INCONNU')}${oddsBadge}
        ${badge(calibration.validated_markets && calibration.validated_markets.length ? 'CALIBRATION PARTIELLE' : 'CALIBRATION ABSENTE', calibration.validated_markets && calibration.validated_markets.length ? 'ok' : '')}
        ${odds.captured_at ? badge('COTE ' + String(odds.age_hours == null ? '?' : odds.age_hours) + ' H') : ''}</div>
      ${renderMarkets(decision)}
      ${renderAvailability(decision)}
      <div class="bi-reasons">${reasons || '<span class="bi-reason">Aucune raison fournie</span>'}</div>
      <div class="bi-formula">p brut = 1 / cote · p sans marge = (1 / cote) / (1 + marge) · edge brut = p modèle − p brut · edge sans marge = p modèle − p sans marge · EV = p modèle × cote − 1${odds.overround ? ' · marge = ' + num(odds.margin * 100, 2) + ' %' : ''}</div>
      <div class="bi-foot">Mode : ${esc(mode || '—')} · Analyse : ${esc((decision.model || {}).as_of || '—')} · Version : ${esc((decision.model || {}).context_version || '—')} · Marchés validés : ${esc((calibration.validated_markets || []).join(', ') || 'aucun')} · Cote : ${esc(odds.source || 'absente')}${odds.captured_at ? ' · ' + esc(odds.captured_at) : ''}</div>
    </article>`;
  }

  function renderAvoid(decisions) {
    const rows = decisions.filter(item => ['avoid', 'no_bet'].includes((item.verdict || {}).verdict));
    if (!rows.length) return '<div class="empty"><strong>Aucune rencontre à éviter dans cet échantillon.</strong>Les matchs sans cote restent affichés séparément, sans être transformés en mauvais matchs.</div>';
    return rows.map(item => `<div class="bi-avoid-row" data-testid="bi-avoid-row">
      <div><strong>${esc(item.match.home_team)} — ${esc(item.match.away_team)}</strong>
      <span class="muted">${esc(item.match.competition || '')} · ${formatKickoff(item.match.kickoff)}</span></div>
      <div class="right"><span class="bi-badge ${verdictClass((item.verdict || {}).verdict)}">${esc(verdictLabel((item.verdict || {}).verdict))}</span>
      <div class="bi-meta">${esc(((item.verdict || {}).reasons || []).map(reasonLabel).join(' · '))}</div></div>
    </div>`).join('');
  }

  function setStatus(text, kind) {
    const node = document.getElementById('bi-status');
    if (!node) return;
    node.textContent = text;
    node.className = 'notice' + (kind ? ' ' + kind : '');
  }

  async function load(force) {
    if (state.loading) return;
    if (state.loaded && !force) return;
    state.loading = true;
    setStatus('Chargement des décisions et vérification de la fraîcheur des cotes…');
    try {
      // TTL 900 s : la clé de cache est (limite, compétition, empreinte des données) ;
      // allonger la TTL réduit les recalculs complets de ~2,8 s pendant une session.
      const response = await fetch(apiBase() + '/api/v3/decisions/upcoming?limit=8&ttl_seconds=900', {headers: {Accept: 'application/json'}});
      const payload = await response.json().catch(() => ({detail: 'Réponse non JSON'}));
      if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : 'HTTP ' + response.status);
      const decisions = payload.decisions || [];
      state.loaded = true;
      const values = decisions.filter(item => ['value_candidate', 'value'].includes((item.verdict || {}).verdict)).length;
      const watch = decisions.filter(item => (item.verdict || {}).verdict === 'watch').length;
      const avoid = decisions.filter(item => ['avoid', 'no_bet'].includes((item.verdict || {}).verdict)).length;
      const count = document.getElementById('bi-count');
      if (count) count.textContent = String(decisions.length);
      const valuesNode = document.getElementById('bi-values');
      if (valuesNode) valuesNode.textContent = String(values);
      const watchNode = document.getElementById('bi-watch');
      if (watchNode) watchNode.textContent = String(watch);
      const avoidNode = document.getElementById('bi-avoid-count');
      if (avoidNode) avoidNode.textContent = String(avoid);
      const badgeNode = document.getElementById('bi-avoid-badge');
      if (badgeNode) badgeNode.textContent = avoid + ' rencontre(s)';
      const container = document.getElementById('bi-decisions');
      if (container) container.innerHTML = decisions.length
        ? decisions.map(renderCard).join('')
        : '<div class="empty"><strong>Aucune rencontre évaluable.</strong>Le moteur n\'a pas trouvé d\'historique compatible ou aucune rencontre future n\'est disponible.</div>';
      const avoidContainer = document.getElementById('bi-avoid');
      if (avoidContainer) avoidContainer.innerHTML = renderAvoid(decisions);
      setStatus(`${decisions.length} rencontre(s) évaluée(s) · ${values} candidat(s) valeur · ${watch} à surveiller · ${avoid} sans sélection conseillée. Les cotes sont contrôlées avant toute décision.`, 'ok');
    } catch (error) {
      setStatus('Décisions indisponibles : ' + error.message, 'error');
      const container = document.getElementById('bi-decisions');
      if (container) container.innerHTML = '<div class="empty"><strong>Impossible de charger les décisions.</strong>Vérifiez que le backend local répond, puis rechargez.</div>';
    } finally {
      state.loading = false;
    }
  }

  function wire() {
    const reload = document.getElementById('bi-reload');
    if (reload) reload.addEventListener('click', () => load(true));
    document.addEventListener('click', event => {
      const target = event.target.closest('[data-page="betting"]');
      if (target) setTimeout(() => load(false), 0);
    });
    if (document.getElementById('page-betting')?.classList.contains('active')) load(false);
  }

  window.MatchIQBetting = {load};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();
})();
