// Power-up and Updates groups for the Controller tab.
//
// Power-up: what the controller can do by itself after a power cycle. That
// is the program it has loaded, whether it loads one at power-up, and which
// configurable inputs (CI0-CI7) can start, resume or enable the arm.
// Updates: every version the controller reports, the path to the site's
// target release, and the checks to run before and after.
//
// The rows have the same shape as controllerRows(), so the card draws them
// the same way. Every source is optional: an older gateway lacks the routes,
// and a missing answer shows as "not reported", never as fine.

const NOT = 'not reported';

function adder(rows) {
  return (group, label, value, tone = '', detail = '', more = '') =>
    rows.push({ group, label, value: value ?? NOT,
      tone: value == null ? 'warn' : tone, detail, more });
}

/** Rows for the Power-up group. Pure. */
export function powerUpRows(p) {
  const rows = [];
  const add = adder(rows);
  const G = 'Power-up';
  if (!p) {
    add(G, 'Power-up report', null, 'warn',
      'This gateway is older than the power-up report (fairino-fws #66).');
    return rows;
  }
  add(G, 'Loaded program', p.loaded_program || 'none',
    p.loaded_program ? 'warn' : 'ok',
    p.program_state ? `State: ${p.program_state}.` : '');
  const al = p.auto_load || {};
  add(G, 'Loads a program at power-up',
    al.known ? (al.enabled ? `yes: ${al.program || '?'}` : 'no') : 'unknown',
    al.known ? (al.enabled ? 'bad' : 'ok') : 'warn',
    al.known ? (al.last_program ? `Last program: ${al.last_program}.` : '')
      : 'Press "read power-up setting" to read it from the controller (about 15 s).',
    al.known ? '' : (al.why || ''));
  const inputs = Array.isArray(p.configurable_inputs) ? p.configurable_inputs : null;
  if (inputs) {
    const starters = inputs.filter((r) => r.can_start);
    const used = inputs.filter((r) => r.code);
    add(G, 'Inputs that can start the arm',
      starters.length ? starters.map((r) => r.input).join(', ') : 'none',
      starters.length ? 'warn' : 'ok',
      starters.map((r) => `${r.input}: ${r.function}`).join('. '),
      used.map((r) => `${r.input}: ${r.function}`).join('\n'));
  } else {
    add(G, 'Inputs that can start the arm', null, 'warn',
      p.configurable_inputs_note || '');
  }
  (p.warnings || []).forEach((w, i) =>
    add(G, i ? '' : 'Before a power cycle', 'check', 'warn', w));
  return rows;
}

const BOARD_ORDER = ['control_box', 'joint_1', 'joint_2', 'joint_3',
  'joint_4', 'joint_5', 'joint_6', 'end_board'];

function boardLabel(name) {
  const m = /^joint_(\d)$/.exec(name);
  if (m) return `Joint ${m[1]} drive`;
  return name.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
}

/** Rows for the Versions and Upgrade groups. Pure. */
export function updateRows(u, packages, install) {
  const rows = [];
  const add = adder(rows);
  if (!u) {
    add('Versions', 'Update center', null, 'warn',
      'This gateway is older than the update center (fairino-fws #68).');
    return rows;
  }
  const v = u.versions || {};
  add('Versions', 'Model', v.model);
  add('Versions', 'Robot software', v.robot_software,
    u.support === 'verified' ? 'ok' : 'warn',
    u.support ? `Support: ${u.support}.` : '');
  add('Versions', 'QNX', v.qnx);
  const fwv = v.firmware || null;
  const hwv = v.hardware || null;
  if (fwv) {
    const names = BOARD_ORDER.filter((n) => n in fwv)
      .concat(Object.keys(fwv).filter((n) => !BOARD_ORDER.includes(n)));
    names.forEach((n) => add('Versions', boardLabel(n), fwv[n], '',
      hwv && hwv[n] ? `Hardware ${hwv[n]}.` : ''));
  } else {
    add('Versions', 'Board firmware', null);
  }

  const G = 'Upgrade';
  const path = u.path || {};
  const steps = Array.isArray(path.steps) ? path.steps : [];
  add(G, 'Target', u.target, '',
    u.newest_known && u.newest_known !== u.target
      ? `Newest release FWS knows: ${u.newest_known}.` : '');
  add(G, 'Upgrade path', steps.length ? steps.join(' then ') : 'nothing to do',
    steps.length ? 'warn' : 'ok', path.why || '');
  const changes = Array.isArray(path.changes_on_the_way) ? path.changes_on_the_way : [];
  if (changes.length) {
    const text = (r) => (Array.isArray(r.for_fws) ? r.for_fws : [r.for_fws])
      .filter(Boolean).join(' ');
    add(G, 'Changes on the way', `${changes.length} releases`, 'warn',
      `What changes for FWS in ${changes.map((r) => r.version).join(', ')} `
      + '(tap for the list).',
      changes.map((r) => `${r.version}: ${text(r)}`).join('\n'));
  }
  (u.before_upgrade || []).forEach((c, i) =>
    add(G, i ? '' : 'Before upgrading', 'check', '', c));
  (u.after_upgrade || []).forEach((c, i) =>
    add(G, i ? '' : 'After upgrading', 'check', '',
      `${c.check}: ${c.why}.`, c.route || ''));

  const enabled = packages ? packages.enabled : null;
  add(G, 'Installing from FWS',
    enabled == null ? null : enabled ? 'on' : 'off',
    enabled ? 'warn' : '',
    enabled == null ? ''
      : enabled ? 'Robot software and QNX only, one typed confirmation each.'
        : 'Off in the gateway config (features.enable_controller_updates).');
  const pk = packages && Array.isArray(packages.packages) ? packages.packages : [];
  if (pk.length) {
    add(G, 'Staged packages', String(pk.length), '',
      pk.map((p) => `${p.name} (${Math.round(p.bytes / 1e6)} MB)`).join(', '));
  }
  const job = install && install.install;
  if (job) {
    add(G, 'Last install', job.done ? (job.ok ? 'finished' : 'FAILED')
      : 'running', job.done ? (job.ok ? 'ok' : 'bad') : 'warn',
    `${job.package}. ${job.upgrade_state_means || ''}`.trim());
  }
  add(G, 'Joint drive firmware', 'not from FWS', '',
    'Boot-mode flashing stays refused: a failed flash can leave a joint '
    + 'dead. Use Fairino\'s own tool.');
  return rows;
}
