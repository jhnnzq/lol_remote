// Modo demo: simula o cliente do LoL inteiro dentro do navegador.
// Só é carregado com ?demo=1. As ações param aqui: nada é enviado pro servidor nem pro LoL.
// O formato do estado é o mesmo do build_state()/build_champ_select() do lol_remote.py.
const Demo = (() => {
  const LANE_IDS = ['TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY'];
  const MODES = [[420, 'Ranqueada Solo/Duo'], [440, 'Ranqueada Flex'], [400, 'Normal (Escolha Alternada)'],
    [450, 'ARAM'], [2400, 'ARAM: Desordem']];
  const ORDER = [[0], [5, 6], [1, 2], [7, 8], [3, 4], [9]];  // ordem de escolha; você começa na posição 1
  let ME = 1;  // muda quando você troca de ordem, igual no cliente

  let data = null, champs = [], pool = [39, 103];  // pool de mentira: não mexe na sua
  let phase = 'None', auto = false, lobby = null, response = 'None', cs = null, pages = [], nextId = 100;
  let jobs = [], deadline = 0, onEnd = null, startedAt = 0, paused = false, last = Date.now(), sent = '';

  const rnd = n => Math.floor(Math.random() * n);
  const shuffle = a => a.map(x => [Math.random(), x]).sort((x, y) => x[0] - y[0]).map(x => x[1]);
  const later = (ms, fn) => jobs.push({ at: Date.now() + ms, fn });
  const until = (ms, fn) => { deadline = Date.now() + ms; onEnd = fn; };
  const go = p => { phase = p; jobs = []; deadline = 0; onEnd = null; };

  // ---------- fases ----------
  const makeLobby = q => ({ queueId: q, first: (lobby && lobby.first) || 'MIDDLE', second: (lobby && lobby.second) || 'TOP' });
  const isAram = q => q === 450 || q === 2400;
  let pens = [];  // punições de fila simuladas
  const punish = (kind, me, ms) => { pens = [{ kind, me, name: me ? 'Você' : 'Amigo (demo)', endsAt: Date.now() + ms }]; };
  // ---------- skins, chat, convites e fim de jogo simulados ----------
  const G = '/lol-game-data/assets/', ICONS = ['3153_Fighter_T3_BladeOfTheRuinedKing', '3006_Class_T2_BerserkersGreaves', '3031_Marksman_T3_InfinityEdge', '3157_Mage_T3_ZhonyasHourglass',
    '3020_Class_T2_SorcerersShoes', '3089_Mage_T3_Deathcap', '3078_Fighter_T4_TrinityForce', '3047_Class_T2_NinjaTabi', '3065_Tank_T3_SpiritVisage'].map(n => `${G}ASSETS/Items/Icons2D/${n}.png`);
  const skinCache = {};
  let invites = [], invited = [], guests = [], chat = [], chatN = 0, live = null, end = null;
  function skinsOf(id) {  // vêm do mesmo site das imagens; aqui você "tem" todas
    if (!id) return [];
    if (!skinCache[id]) {
      skinCache[id] = [];
      fetch(`https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/v1/champions/${id}.json`).then(r => r.json()).then(d => {
        skinCache[id] = d.skins.map(k => ({ id: k.id, name: k.name, img: k.tilePath, kids: (k.chromas || []).map(c => ({ id: c.id, name: c.name, colors: (c.colors || []).slice(0, 2), img: c.chromaPath })) }));
        publish();
      }).catch(() => {});
    }
    return skinCache[id];
  }
  const PHRASES = ['oi', 'bora', 'posso ir de main?', 'gank no top pfv', 'boa', 'tamo junto', 'quem banir?', 'vou de suporte'];
  function say(from, text) { chat.push({ id: String(++chatN), text, me: from === 'me', name: typeof from === 'string' && from !== 'me' ? from : '', cell: typeof from === 'number' ? from : null }); }
  // conversas privadas simuladas
  const ago = min => new Date(Date.now() - min * 60000).toISOString();
  const dmPeople = [['Ana', 'chat', ''], ['Bia', 'chat', 'inGame'], ['Caio', 'mobile', ''], ['Duda', 'offline', '']].map(([name, on, status], i) => ({ id: 'dm' + i, name, on, status, lol: true, unread: 0, group: i < 2 ? 1 : 0, icon: 29 - i, msgs: [] }));
  dmPeople[1].msgs = [{ id: 'b1', text: 'gg ontem', me: false, at: ago(1500) }, { id: 'b2', text: 'jogou muito', me: true, at: ago(1498) }];
  let dmFrom = '';
  function dmSay(p, text, me) { p.msgs.push({ id: 'm' + (++chatN), text, me, at: ago(0) }); if (!me) { dmFrom = p.id; p.unread++; } }
  // elo, plano, avisos, grupo e amizade simulados
  let requests = [], demoLead = true, friendIn = true, notify = { ok: true, on: false, topic: '' };
  const plan = { TOP: { ban: [], pick: [] }, JUNGLE: { ban: [], pick: [] }, MIDDLE: { ban: [238, 157], pick: [39, 103] }, BOTTOM: { ban: [], pick: [] }, UTILITY: { ban: [], pick: [] } };
  const elo = [{ name: 'Solo/Duo', tier: 'GOLD', div: 'II', lp: 47, wins: 58, losses: 51, left: 0, delta: 21, count: 1 }, { name: 'Flex', tier: '', div: '', lp: 0, wins: 2, losses: 1, left: 2, delta: null, count: 0 }];
  const roomOf = () => phase === 'ChampSelect' ? 'championSelect' : phase === 'EndOfGame' || phase === 'PreEndOfGame' ? 'postGame'
    : ['Lobby', 'Matchmaking', 'ReadyCheck'].includes(phase) ? 'customGame' : null;
  let lastRoom = null;
  function chatState() {
    const room = roomOf();
    if (room !== lastRoom) { lastRoom = room; chat = []; if (room) say(speaker(), PHRASES[rnd(3)]); }
    return room && { room, messages: chat.slice(-60) };
  }
  function speaker() {
    if (phase === 'ChampSelect') { const o = cs.team.slice(0, 5).filter(m => m.cell !== ME); return o[rnd(o.length)].cell; }
    return 'Amigo (demo)';
  }
  function fakeBoard(done) {
    const ids = shuffle(champs.filter(c => c.id < 10000)).slice(0, 10).map(c => c.id);
    if (!ids.includes(39)) ids[1] = 39; else { ids.splice(ids.indexOf(39), 1); ids.splice(1, 0, 39); }
    const team = (from, mine) => {
      const players = ids.slice(from, from + 5).map((champ, i) => ({ name: `Jogador ${from + i + 1}`, champ, level: 9 + rnd(8), k: rnd(12), d: rnd(9), a: rnd(14), cs: 60 + rnd(160), me: from + i === 1,
        items: shuffle(ICONS).slice(0, 3 + rnd(4)), dead: !done && rnd(5) === 0, ...(done ? { gold: 7000 + rnd(9000), dmg: 6000 + rnd(30000) } : {}) }));
      return { mine, win: mine, players, kills: players.reduce((a, p) => a + p.k, 0) };
    };
    return { teams: [team(0, true), team(5, false)], win: true, length: 1874 };
  }
  function toEnd() {
    toLobby(); go('PreEndOfGame');
    const board = fakeBoard(true), who = t => t.players.filter(p => !p.me).map(p => ({ puuid: p.name, name: p.name, champ: p.champ, ally: t.mine, done: false }));
    end = { board, honor: { left: 2, votes: 2, players: board.teams.flatMap(who) } };
    until(60000, () => { end.honor = null; go('EndOfGame'); });
  }
  const history = () => hist || (hist = [0, 1, 2, 3].map(i => ({ ...fakeBoard(true), id: i + 1, win: i !== 2, queueName: MODES[i % 3][1], length: 1500 + i * 130 })));
  let hist = null;
  function toHome() {
    guests = []; invited = []; go('None'); lobby = null; cs = null; }
  function toLobby(q) { lobby = makeLobby(q || (lobby && lobby.queueId) || 420); cs = null; go('Lobby'); }
  function toQueue() { go('Matchmaking'); startedAt = Date.now(); later(6000, toReady); }
  function toReady() {
    go('ReadyCheck'); response = 'None';
    until(12000, () => toLobby());
    if (auto) later(400, accept);
  }
  function accept() {
    if (phase !== 'ReadyCheck' || response !== 'None') return;
    response = 'Accepted'; onEnd = null;
    later(1800, toChampSelect);
  }
  function toChampSelect() {
    if (isAram(lobby.queueId)) toAram(lobby.queueId === 2400);
    else { newClassic(); toPlanning(); }
  }
  function toGame() { cs = null; go('InProgress'); live = { ...fakeBoard(false), startedAt: Date.now() - 754000 }; }

  // ---------- seleção ----------
  const fixedBans = () => cs.team.map(m => m.ban).filter(x => x > 0);
  const unavailable = () => [...new Set([...fixedBans(), ...cs.team.filter(m => m.locked).map(m => m.champ)])];
  function pickRandom(lane, avoid = []) {
    const no = new Set([...unavailable(), ...cs.team.map(m => m.champ || m.intent), ...avoid]);
    const free = champs.filter(c => !no.has(c.id));
    const list = free.filter(c => !lane || c.lanes.includes(lane));
    return (list.length ? list : free)[rnd((list.length ? list : free).length)].id;
  }
  function member(cell, pos, spells = [4, 14]) {
    return { cell, pos, champ: 0, intent: 0, locked: false, ban: 0, spells: [...spells] };
  }
  function newClassic() {
    const mine = LANE_IDS.includes(lobby.first) ? lobby.first : LANE_IDS[rnd(5)];
    const rest = shuffle(LANE_IDS.filter(p => p !== mine));
    const lanes = [rest[0], mine, ...rest.slice(1), ...shuffle(LANE_IDS)];
    ME = 1;
    cs = { swap: null, refused: [], mode: 'CLASSIC', map: 11, step: 'PLANNING', turn: -1, banHover: 0, offer: [], bench: [], rerolls: 0,
      team: lanes.map((p, i) => member(i, p, p === 'JUNGLE' ? [4, 11] : [4, 14])) };
  }
  function allyIntents() { for (const i of [0, 2, 3, 4]) if (!cs.team[i].intent) cs.team[i].intent = pickRandom(cs.team[i].pos); }
  function toPlanning() {
    go('ChampSelect'); cs.step = 'PLANNING';
    for (const i of [0, 1, 2, 3, 4]) if (i !== ME && !cs.team[i].intent) later(1000 + rnd(5000), () => { cs.team[i].intent = pickRandom(cs.team[i].pos); });
    until(15000, toBans);
  }
  function toBans() {
    go('ChampSelect'); cs.step = 'BAN'; cs.banHover = 0;
    cs.team.forEach((m, i) => {
      if (i !== ME && !m.ban) later(2000 + rnd(8000), () => { m.ban = Math.random() < .1 ? -1 : pickRandom(); bansDone(); });
    });
    until(27000, () => { cs.team.forEach(m => { m.ban = m.ban || -1; }); toPick(0); });
  }
  function bansDone() {
    if (cs.team.every(m => m.ban)) { jobs = []; until(1500, () => toPick(0)); }
  }
  function toPick(turn) {
    if (turn >= ORDER.length) return toFinal(20000);
    go('ChampSelect'); cs.step = 'PICK'; cs.turn = turn;
    const group = ORDER[turn];
    for (const i of group) if (i !== ME && !cs.team[i].locked) later(2000 + rnd(4000), () => lock(i, 0));
    until(27000, () => group.forEach(i => { if (!cs.team[i].locked) lock(i, i === ME ? cs.team[i].champ : 0); }));
  }
  function lock(i, id) {
    const m = cs.team[i];
    if (!id) id = i < 5 && m.intent && !unavailable().includes(m.intent) ? m.intent : 0;
    if (!id || unavailable().includes(id)) id = pickRandom(m.pos);
    m.champ = id; m.locked = true;
    if (ORDER[cs.turn].every(x => cs.team[x].locked)) { const t = cs.turn; jobs = []; until(700, () => toPick(t + 1)); }
  }
  function toFinal(ms) { go('ChampSelect'); cs.step = 'FINAL'; until(ms, toGame); }
  function toAram(mayhem) {
    ME = 1;
    cs = { swap: null, refused: [], mode: mayhem ? 'KIWI' : 'ARAM', map: 12, step: 'FINAL', turn: -1, banHover: 0, offer: [], bench: [], rerolls: 2,
      team: [0, 1, 2, 3, 4].map(i => member(i, '', [4, 32])) };
    cs.team.forEach(m => { m.champ = pickRandom(); m.locked = true; });
    if (!mayhem) { for (let i = 0; i < 4; i++) cs.bench.push(pickRandom('', cs.bench)); return toFinal(60000); }
    const me = cs.team[ME];
    me.champ = 0; me.locked = false;
    for (let i = 0; i < 3; i++) cs.offer.push(pickRandom('', cs.offer));
    go('ChampSelect'); cs.step = 'OFFER';
    until(30000, () => lockOffer(me.champ || cs.offer[0]));
  }
  function lockOffer(id) {
    const me = cs.team[ME];
    me.champ = id; me.locked = true;
    cs.bench = cs.offer.filter(x => x !== id); cs.offer = [];
    toFinal(45000);
  }

  // ---------- trocas com aliados ----------
  const SWAP_KINDS = ['position', 'champion', 'order'];
  const swapId = (kind, cell) => SWAP_KINDS.indexOf(kind) * 10 + cell;
  function canSwap(kind, cell) {
    const a = cs.team[ME], b = cs.team[cell];
    if (kind === 'champion') return a.locked && b.locked;
    if (cs.map !== 11) return false;
    return kind === 'position' || (['PLANNING', 'BAN', 'PICK'].includes(cs.step) && !a.locked && !b.locked);
  }
  function swapState(kind, cell) {
    if (cs.swap && cs.swap.kind === kind) return cs.swap.cell === cell ? cs.swap.state : 'INVALID';
    return canSwap(kind, cell) && !cs.refused.includes(swapId(kind, cell)) ? 'AVAILABLE' : 'INVALID';
  }
  const swaps = () => SWAP_KINDS.flatMap(kind => cs.team.slice(0, 5).filter(m => m.cell !== ME && (cs.map === 11 || kind === 'champion'))
    .map(m => ({ kind, id: swapId(kind, m.cell), cell: m.cell, state: swapState(kind, m.cell) })));
  function openSwap(kind, cell, state, ms) { cs.swap = { kind, cell, state, at: Date.now() + ms }; }
  function endSwap(yes) {
    const { kind, cell, state } = cs.swap, a = cs.team[ME], b = cs.team[cell];
    cs.swap = null;
    if (!yes || !canSwap(kind, cell)) { if (state === 'SENT') cs.refused.push(swapId(kind, cell)); return; }
    if (kind === 'position') [a.pos, b.pos] = [b.pos, a.pos];
    else if (kind === 'champion') [a.champ, b.champ] = [b.champ, a.champ];
    else {  // ordem: os dois trocam de assento; o ban fica com o assento
      [a.cell, b.cell] = [b.cell, a.cell]; [a.ban, b.ban] = [b.ban, a.ban];
      cs.team[a.cell] = a; cs.team[b.cell] = b; ME = a.cell; cs.refused = [];
      if (cs.step === 'PICK' && ORDER[cs.turn].every(x => cs.team[x].locked)) return toPick(cs.turn + 1);
      const end = deadline;  // refaz os turnos dos simulados sem mexer no relógio
      ({ PLANNING: toPlanning, BAN: toBans, PICK: () => toPick(cs.turn) })[cs.step]();
      deadline = end;
      if (cs.step === 'BAN') bansDone();
    }
  }

  // ação atual do jogador, igual ao my_action() do servidor
  function action() {
    const me = cs.team[ME];
    if (cs.step === 'BAN' && !me.ban) return { id: 1, type: 'ban', inProgress: true, championId: cs.banHover };
    if (me.locked || cs.step === 'FINAL') return null;
    const inProgress = cs.step === 'OFFER' || (cs.step === 'PICK' && ORDER[cs.turn].includes(ME));
    return { id: 2, type: 'pick', inProgress, championId: me.champ };
  }
  function turn() {
    if (cs.step === 'BAN') {
      const left = cs.team.filter(m => !m.ban);
      return left.length ? { type: 'ban', mine: !cs.team[ME].ban, ally: left.some(m => m.cell < 5) } : null;
    }
    if (cs.step === 'OFFER') return { type: 'pick', mine: true, ally: true };
    if (cs.step !== 'PICK') return null;
    const left = ORDER[cs.turn].filter(i => !cs.team[i].locked);
    return left.length ? { type: 'pick', mine: left.includes(ME), ally: left.some(i => i < 5) } : null;
  }

  // ---------- estado no formato do servidor ----------
  function champSelect() {
    const all = champs.map(c => c.id), me = cs.team[ME], act = action();
    const show = m => ({ cell: m.cell, championId: m.champ || (m.cell < 5 ? m.intent : 0), locked: m.locked,
      position: m.cell < 5 ? m.pos : '', me: m.cell === ME, order: m.cell < 5 && cs.map === 11 ? m.cell + 1 : 0 });
    return {
      myTeam: cs.team.slice(0, 5).map(show), theirTeam: cs.team.slice(5).map(show),
      bans: { ally: cs.team.slice(0, 5).map(m => m.ban).filter(Boolean), enemy: cs.team.slice(5).map(m => m.ban).filter(Boolean) },
      swaps: swaps(), unavailable: unavailable(),
      timer: { phase: { PLANNING: 'PLANNING', FINAL: 'FINALIZATION' }[cs.step] || 'BAN_PICK', endsAt: deadline },
      turn: turn(), myBanPending: cs.map === 11 && !me.ban, action: act,
      me: { championId: me.champ || me.intent, locked: me.locked, spell1: me.spells[0], spell2: me.spells[1], position: me.pos, skin: me.skin && Math.floor(me.skin / 1000) === me.champ ? me.skin : me.champ * 1000 },
      skins: skinsOf(me.champ),
      pickable: cs.offer.length ? cs.offer : all, offer: cs.offer, bannable: [],  // como o cliente real: sem lista, mostra todos
      bench: cs.bench, rerolls: cs.step === 'FINAL' && cs.map === 12 ? cs.rerolls : 0, gameMode: cs.mode, mapId: cs.map,
    };
  }
  function build() {
    if (phase === 'Offline') return { connected: false, autoAccept: auto };
    const d = { connected: true, phase, autoAccept: auto };
    if (phase === 'None' || phase === 'Lobby') d.queues = MODES.map(([id, name]) => ({ id, name }));
    if (lobby && ['Lobby', 'Matchmaking', 'ReadyCheck'].includes(phase)) {
      d.lobby = { queueId: lobby.queueId, queueName: MODES.find(q => q[0] === lobby.queueId)[1],
        showPositions: !isAram(lobby.queueId), first: lobby.first, second: lobby.second, isLeader: demoLead, canKick: demoLead,
        members: [{ name: 'Você', leader: demoLead, me: true, id: 100 }, ...(friendIn ? [{ name: 'Amigo (demo)', leader: !demoLead, me: false, id: 101 }] : []), ...guests.map((name, i) => ({ name, leader: false, me: false, id: 200 + i }))], canInvite: true, invited };
    }
    if (['None', 'Lobby', 'Matchmaking'].includes(phase)) d.penalties = pens.filter(p => p.endsAt > Date.now() && (p.kind === 'LOW_PRIORITY') === (phase === 'Matchmaking') && (phase !== 'None' || p.me));
    if (phase === 'Matchmaking') d.search = { startedAt, estimated: 90 };
    if (phase === 'ReadyCheck') d.readyCheck = { state: 'InProgress', response, endsAt: deadline };
    if (phase === 'ChampSelect') d.champSelect = champSelect();
    if (['None', 'Lobby', 'Matchmaking', 'PreEndOfGame', 'EndOfGame'].includes(phase)) { d.invites = invites; d.requests = requests; }
    if (['None', 'Lobby', 'EndOfGame'].includes(phase)) d.elo = elo;
    if (phase === 'InProgress') d.live = live;
    if (phase === 'PreEndOfGame' || phase === 'EndOfGame') d.end = end;
    d.chat = chatState();
    const from = dmPeople.find(p => p.id === dmFrom && p.unread);
    d.dms = { unread: dmPeople.reduce((n, p) => n + p.unread, 0), id: from ? from.id : '', from: from ? from.name : '' };
    return d;
  }
  function publish() {
    const d = build(), key = JSON.stringify(d);
    if (key === sent) return;
    sent = key;
    onState({ ...JSON.parse(key), serverNow: Date.now() });
  }
  function tick() {
    const now = Date.now(), dt = now - last;
    last = now;
    if (paused) {  // empurra todos os prazos: o tempo fica parado
      if (deadline) deadline += dt;
      startedAt += dt;
      if (live) live.startedAt += dt;
      pens.forEach(p => { p.endsAt += dt; });
      if (cs && cs.swap) cs.swap.at += dt;
      jobs.forEach(j => { j.at += dt; });
    } else {
      for (let j; (j = jobs.find(x => x.at <= now));) { jobs.splice(jobs.indexOf(j), 1); j.fn(); }
      if (cs && cs.swap && now >= cs.swap.at) endSwap(cs.swap.state === 'SENT' && Math.random() < .75);
      if (deadline && now >= deadline && onEnd) { const fn = onEnd; onEnd = null; fn(); }
    }
    publish();
  }

  // ---------- runas ----------
  const toPage = ([primaryStyleId, subStyleId, selectedPerkIds]) => ({ primaryStyleId, subStyleId, selectedPerkIds });
  function setCurrent(id) { pages.forEach(p => { p.current = p.id === id; }); }
  function newPage(name, rec, editable = true) {
    const p = { id: nextId++, name, current: false, editable, ...toPage(rec) };
    pages.push(p);
    return p;
  }
  function recommended() {
    const me = cs && cs.team[ME], id = me && (me.champ || me.intent);
    if (!id) return null;
    const byLane = data.recs[id] || {};
    const list = byLane[cs.map === 12 ? 'ARAM' : me.pos] || Object.values(byLane)[0] || [];
    const name = `LoL Remote · ${champs.find(c => c.id === id).name}`.slice(0, 25);
    return list.map(r => ({ name, ...toPage(r) }));
  }
  function savePage(b, old) {
    const values = { name: String(b.name || 'LoL Remote').slice(0, 25), primaryStyleId: b.primaryStyleId,
      subStyleId: b.subStyleId, selectedPerkIds: b.selectedPerkIds };
    if (!old) { old = { id: nextId++, editable: true }; pages.push(old); }
    Object.assign(old, values);
    setCurrent(old.id);
  }

  // ---------- as mesmas rotas do servidor ----------
  const fail = error => ({ ok: false, error });
  const need = (cond, fn) => { if (!cond) return fail('Não disponível nesta tela'); fn(); };
  const ROUTES = {
    'GET /api/state': () => ({ ...build(), serverNow: Date.now() }),
    'GET /api/static': () => data.bundle,
    'POST /api/launch': () => need(phase === 'Offline', () => later(1500, toHome)),
    'POST /api/autoaccept': b => { auto = !!b.enabled; if (auto) accept(); },
    'POST /api/lobby': b => toLobby(b.queueId),
    'POST /api/lobby/leave': () => toHome(),
    'POST /api/positions': b => need(lobby, () => {
      lobby.first = b.first; lobby.second = b.first === 'FILL' ? 'UNSELECTED' : b.second;
    }),
    'POST /api/queue/start': () => build().penalties.length ? fail('O LoL bloqueou a fila por um tempo') : need(phase === 'Lobby', toQueue),
    'POST /api/queue/stop': () => need(phase === 'Matchmaking', () => toLobby()),
    'POST /api/accept': () => need(phase === 'ReadyCheck', accept),
    'POST /api/decline': () => need(phase === 'ReadyCheck' && response === 'None', () => {
      response = 'Declined'; onEnd = null; later(1500, () => toLobby());
    }),
    'POST /api/playagain': () => toLobby(),
    'POST /api/reconnect': () => toGame(),
    'POST /api/champ': b => {
      const a = cs && action(), id = b.championId, me = cs && cs.team[ME];
      if (!a) return fail('Nada pra escolher agora');
      if (b.lock && !a.inProgress) return fail('Ainda não é a sua vez');
      if (unavailable().includes(id)) return fail('Campeão indisponível');
      if (a.type === 'ban') { if (b.lock) { me.ban = id; bansDone(); } else cs.banHover = id; }
      else if (!b.lock) { if (a.inProgress) me.champ = id; else me.intent = id; }
      else if (cs.step === 'OFFER') lockOffer(id);
      else lock(ME, id);
    },
    'POST /api/swap': b => {
      const now = cs && swaps().find(s => s.kind === b.kind && s.id === b.id && s.cell === b.cell);
      const needs = { request: 'AVAILABLE', cancel: 'SENT', accept: 'RECEIVED', decline: 'RECEIVED' }[b.action];
      if (!now || now.state !== needs) return fail('Essa troca não está mais disponível');
      if (b.action === 'request') openSwap(b.kind, b.cell, 'SENT', 3500);
      else if (b.action === 'cancel') cs.swap = null;
      else endSwap(b.action === 'accept');
    },
    'POST /api/bench': b => need(cs && cs.bench.includes(b.championId), () => {
      const me = cs.team[ME];
      cs.bench[cs.bench.indexOf(b.championId)] = me.champ; me.champ = b.championId;
    }),
    'POST /api/reroll': () => need(cs && cs.map === 12 && cs.rerolls > 0, () => {
      const me = cs.team[ME], id = pickRandom('', cs.bench);
      cs.rerolls--; cs.bench.push(me.champ); me.champ = id;
    }),
    'POST /api/spells': b => need(cs, () => { cs.team[ME].spells = [b.spell1Id, b.spell2Id]; }),
    'POST /api/debug': () => fail('No modo demo não há diagnóstico pra salvar'),
    'GET /api/plan': () => ({ ok: true, plan }),
    'POST /api/plan': b => {
      const row = plan[b.lane], ids = row[b.kind].filter(x => x !== b.championId);
      if (b.add && ids.length >= 6) return fail('Cabem até 6 campeões. Tire um antes.');
      row[b.kind] = b.add ? [...ids, b.championId] : ids;
      return { ok: true, plan };
    },
    'GET /api/notify': () => notify,
    'POST /api/notify': b => (notify = { ok: true, on: !!b.on, topic: 'canal-de-mentira-do-demo' }),
    'POST /api/notify/test': () => fail('No modo demo nada é enviado. Teste no app normal.'),
    'POST /api/member': b => need(phase === 'Lobby' && demoLead, () => {
      if (b.action === 'promote') demoLead = false;
      else if (b.id === 101) friendIn = false; else guests = guests.filter((_, i) => 200 + i !== b.id);
    }),
    'POST /api/request': b => { requests = requests.filter(r => r.id !== b.id); },
    'GET /api/pool': () => ({ ok: true, champions: pool }),
    'POST /api/pool': b => {
      pool = pool.filter(x => x !== b.championId);
      if (b.add) pool.push(b.championId);
      return { ok: true, champions: pool };
    },
    'POST /api/skin': b => {
      const ok = cs && skinsOf(cs.team[ME].champ).some(k => k.id === b.skinId || k.kids.some(c => c.id === b.skinId));
      if (!ok) return fail('Essa skin não está disponível agora');
      cs.team[ME].skin = b.skinId;
    },
    'POST /api/chat': b => {
      const text = String(b.text || '').trim();
      if (!roomOf() || !text) return fail('O chat não está aberto agora');
      say('me', text);
      const room = roomOf();
      setTimeout(() => { if (roomOf() === room) { say(speaker(), PHRASES[rnd(PHRASES.length)]); publish(); } }, 1800);
    },
    'GET /api/dms': () => ({ friends: dmPeople.map(({ msgs, ...p }) => ({ ...p, last: msgs.length ? msgs[msgs.length - 1].text : '' })),
      groups: [{ id: 1, name: 'Duo' }, { id: 0, name: 'Geral' }] }),
    'POST /api/dm': b => {
      const p = dmPeople.find(x => x.id === b.id), text = String(b.text || '').trim();
      if (!p || !text) return fail('Não achei esse amigo');
      dmSay(p, text, true);
      if (p.on !== 'offline') setTimeout(() => { dmSay(p, PHRASES[rnd(PHRASES.length)], false); publish(); }, 1800);
    },
    'GET /api/friends': () => ({ friends: [['Ana', ''], ['Bia', 'outOfGame'], ['Caio', 'inGame'], ['Duda', 'hosting_NORMAL']].map(([name, status], i) =>
      ({ id: i + 1, name, status, away: false, in: guests.includes(name), invited: invited.includes(name) })) }),
    'POST /api/invite': b => need(phase === 'Lobby', () => {
      const name = ['Ana', 'Bia', 'Caio', 'Duda'][b.id - 1];
      invited = [...invited, name];
      later(3000, () => { invited = invited.filter(n => n !== name); if (name !== 'Caio') guests = [...guests, name]; });
    }),
    'POST /api/invite/answer': b => { invites = invites.filter(i => i.id !== b.id); if (b.accept) toLobby(450); },
    'POST /api/honor': b => {
      const h = end && end.honor, p = h && h.players.find(x => x.puuid === b.puuid);
      if (!p || p.done || !h.left) return fail('A votação de honra já fechou');
      p.done = true; h.left--;
    },
    'GET /api/history': () => ({ games: history() }),
    'GET /api/runes': () => pages,
    'POST /api/runes/select': b => need(pages.some(p => p.id === b.id), () => setCurrent(b.id)),
    'POST /api/runes/save': b => savePage(b, pages.find(p => p.id === b.id && p.editable)),
    'GET /api/runes/recommended': () => {
      const list = recommended();
      return list ? { ok: true, page: list[0], pages: list } : fail('Escolha um campeão primeiro');
    },
    'POST /api/runes/recommended': b => savePage(b, pages.find(p => p.editable && p.name.startsWith('LoL Remote'))),
  };
  async function api(path, method, body) {
    if (path.startsWith('/api/game?id=')) return { status: 200, data: history()[+path.split('=')[1] - 1] || {} };
    if (path.startsWith('/api/dm?id=')) {
      const p = dmPeople.find(x => x.id === decodeURIComponent(path.split('=')[1]));
      if (p && p.unread) { p.unread = 0; setTimeout(publish); }
      return { status: 200, data: { messages: p ? JSON.parse(JSON.stringify(p.msgs)) : [] } };
    }
    const route = ROUTES[`${method} ${path}`];
    const out = route ? route(body || {}) || { ok: true } : fail('O modo demo não conhece essa função');
    const copy = JSON.parse(JSON.stringify(out));
    if (method === 'POST') setTimeout(publish);
    return { status: copy.ok === false ? 400 : 200, data: copy };
  }

  // ---------- atalhos de tela ----------
  function midDraft(turnIdx) {  // seleção já em andamento, com bans feitos
    toLobby(lobby && !isAram(lobby.queueId) ? lobby.queueId : 420);
    newClassic(); allyIntents();
    cs.team.forEach((m, i) => { m.ban = i === 2 ? -1 : pickRandom('', fixedBans()); });
    ORDER.slice(0, turnIdx).flat().forEach(i => { const m = cs.team[i]; m.champ = m.intent || pickRandom(m.pos); m.locked = true; });
  }
  const SCENES = [
    ['Cliente', [
      ['LoL fechado', () => { toHome(); go('Offline'); }],
      ['Início', toHome],
      ['Lobby', () => toLobby(420)],
      ['Te convidaram', () => { invites = [{ id: 'c1', name: 'Ana', queueName: 'ARAM', can: true }]; }],
      ['Pedido de amizade', () => { requests = [{ id: 'r1', name: 'Duda' }]; }],
      ['Amigo mandou mensagem', () => later(700, () => dmSay(dmPeople[0], 'bora uma ranqueada?', false))],
      ['Na fila', () => { toLobby(); toQueue(); }],
      ['Partida encontrada', () => { toLobby(); toReady(); }]]],
    ['Punição de fila', [
      ['Você foi punido', () => { toLobby(420); punish('QUEUE_DODGER', true, 340000); }],
      ['Amigo foi punido', () => { toLobby(400); punish('QUEUE_DODGER', false, 26000); }],
      ['Baixa prioridade', () => { toLobby(420); toQueue(); jobs = []; punish('LOW_PRIORITY', true, 20000); later(26000, toReady); }]]],
    ['Seleção de campeões', [
      ['Planejamento', () => { midDraft(0); newClassic(); toPlanning(); }],
      ['Sua vez de banir', () => { midDraft(0); cs.team.forEach(m => { m.ban = 0; }); toBans(); }],
      ['Sua vez de escolher', () => { midDraft(2); toPick(2); }],
      ['Seu campeão foi banido', () => { midDraft(2); cs.team[ME].intent = cs.team[7].ban; toPick(2); }],
      ['Aliados escolhendo', () => { midDraft(4); toPick(4); }],
      ['Finalização', () => { midDraft(6); toFinal(20000); }],
      ['Skins e chromas', () => { midDraft(6); const m = cs.team[ME], o = cs.team.find(x => x !== m && x.champ === 39); if (o) o.champ = m.champ; m.champ = 39; toFinal(120000); }]]],
    ['Pedidos de troca (aliado pede pra você)', [
      ['Pedem sua rota', () => { midDraft(2); toPick(2); openSwap('position', 3, 'RECEIVED', 20000); }],
      ['Pedem sua ordem', () => { midDraft(0); cs.step = 'PICK'; toPick(0); openSwap('order', 4, 'RECEIVED', 20000); }],
      ['Pedem seu campeão', () => { midDraft(6); toFinal(40000); openSwap('champion', 2, 'RECEIVED', 20000); }]]],
    ['ARAM', [
      ['ARAM (banco e rerolar)', () => { toLobby(450); toAram(false); }],
      ['Desordem (3 opções)', () => { toLobby(2400); toAram(true); }]]],
    ['Partida', [
      ['Em partida', () => { toLobby(); toGame(); }],
      ['Desconectado', () => { toLobby(); go('Reconnect'); }],
      ['Fim de jogo', toEnd]]],
  ];

  // ---------- barra do demo ----------
  const CSS = `
    .demo-bar{display:flex;align-items:center;gap:8px;margin:0 0 6px;padding:8px 10px;border:1px dashed var(--gold);border-radius:12px;font-size:12px}
    .demo-bar b{flex:1;color:var(--gold);line-height:1.3}
    .demo-bar small{display:block;color:var(--muted);font-weight:400;font-size:11px}
    .demo-bar button{border:1px solid var(--line);background:var(--panel2);color:var(--text);border-radius:10px;padding:10px;font-size:12px;font-weight:600;cursor:pointer}
    [data-act="demo"]{display:none!important}`;
  function buildUi() {
    document.head.insertAdjacentHTML('beforeend', `<style>${CSS}</style>`);
    $('.wrap').insertAdjacentHTML('afterbegin', `<div class="demo-bar"><b>🧪 MODO DEMO<small>Nada vai pro LoL</small></b>
      <button data-demo="open">Telas</button><button data-demo="pause">Pausar</button><button data-demo="exit">Sair</button></div>`);
    document.body.insertAdjacentHTML('beforeend', `<div id="demo-sheet" class="sheet-bg hidden"><div class="sheet">
      <div class="sheet-head"><b>Ir para a tela</b><button class="x" data-demo="close" aria-label="Fechar">✕</button></div>
      ${SCENES.map(([title, list], i) => `<div class="label">${title}</div><div class="chips">${list.map(([name], j) =>
        `<button class="chip" data-demo="scene" data-i="${i}" data-j="${j}">${name}</button>`).join('')}</div>`).join('')}
      <div class="hint">Ou jogue do começo: Início → modo → Procurar partida. As outras 9 pessoas são simuladas.</div></div></div>`);
    document.addEventListener('click', e => {
      const t = e.target.closest('[data-demo]');
      if (!t) return;
      const what = t.dataset.demo, sheet = $('#demo-sheet').classList;
      if (what === 'open') sheet.remove('hidden');
      if (what === 'close') sheet.add('hidden');
      if (what === 'pause') { paused = !paused; t.textContent = paused ? 'Continuar' : 'Pausar'; }
      if (what === 'exit') location.href = '/' + (TOKEN ? '?t=' + encodeURIComponent(TOKEN) : '');
      if (what === 'scene') {
        sheet.add('hidden'); $('#sheet').classList.add('hidden'); $('#ed').classList.add('hidden'); $('#pool-sheet').classList.add('hidden');
        closeChat(); ['#friends-sheet', '#game-sheet'].forEach(x => $(x).classList.add('hidden')); dmPeople.forEach(p => { p.unread = 0; });
        requests = []; demoLead = true; friendIn = true; $('#plan-sheet').classList.add('hidden'); $('#notify-sheet').classList.add('hidden');
        invites = []; invited = []; guests = []; end = null; lastRoom = null;
        // passa por uma fase neutra pra tela limpar o que sobrou da cena anterior
        toHome(); publish();
        pens = [];
        SCENES[t.dataset.i][1][t.dataset.j][1]();
        publish(); scrollTo(0, 0);
      }
    });
  }

  function start(d) {
    data = d; champs = d.bundle.champions;
    const rec = (id, lane) => data.recs[id][lane][0];
    newPage('Irelia meio', rec(39, 'MIDDLE'));
    newPage('Thresh', rec(412, 'UTILITY'));
    newPage('Página do cliente', rec(99, 'ARAM'), false);
    setCurrent(pages[0].id);
    buildUi(); loadPool();
    setInterval(tick, 250);
    publish();
  }
  return { start, api };
})();
