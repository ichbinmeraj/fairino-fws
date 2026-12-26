// The gateway writes its refusals for whoever called it, so they name the
// route that does the job: "Set manual with PUT /api/v1/robot/mode". On this
// page the reader is at the cell, and the job is a control on a page. This
// swaps the routes the console has a control for; any other route stays as
// the gateway wrote it, which is still true, only less friendly.
//
// Matched on the method and the route only, so a change of wording around
// it in the gateway keeps working. A route with a {name} part matches any
// name there.

const CONTROLS = [
  ['PUT', '/robot/mode', 'the Mode switch on Operate'],
  ['PUT', '/robot/speed', 'the Global speed buttons on Operate'],
  ['POST', '/errors/reset', 'Reset faults on Operate'],
  ['POST', '/control', 'Take control on Operate'],
  ['POST', '/motion/stop', 'Stop, top right'],
  ['POST', '/safety/stop', 'Stop, top right'],
  ['PUT', '/robot/payload', 'Setup › Payload'],
  ['PUT', '/frames/tool/{}', 'Setup › Tool point'],
  ['PUT', '/frames/work/{}', 'Setup › Work frame'],
  ['PUT', '/force/payload', 'Diagnose › Force'],
  ['POST', '/force/zero', 'Diagnose › Force'],
  ['PUT', '/force/reference', 'Diagnose › Force'],
  ['PUT', '/io/digital/outputs/{}', 'Diagnose › I/O'],
  ['PUT', '/io/analog/outputs/{}', 'Diagnose › I/O'],
  ['PUT', '/programs/{}', 'the Upload .lua button on Programs'],
  ['POST', '/release/programs/{}/check', 'the Release card on Programs'],
  ['POST', '/release/programs/{}/approve', 'the Release card on Programs'],
  ['POST', '/release/programs/{}/preview', 'the Release card on Programs'],
  ['PUT', '/workflow/policy', 'the release setting on Programs'],
  ['PUT', '/points/tables/{}', 'the Teach page'],
  ['POST', '/teach/goto', 'go-to on Teach'],
  ['POST', '/teach/return-home', 'Return home on Teach'],
  ['POST', '/execution/run', 'Run on Programs'],
  ['GET', '/files/-/verdicts', 'the Lua compile verdicts on Developer › Files'],
];

const escape = (s) => s.replace(/[.*+?^$()|[\]\\]/g, '\\$&');

// Longest route first, so /frames/tool/{} wins over /frames/tool.
const RULES = CONTROLS
  .slice()
  .sort((a, b) => b[1].length - a[1].length)
  .map(([method, route, words]) => {
    const path = escape(route).replace(/\\\{\\\}|\{\}/g, '[^\\s/,;:)]*[^\\s/,.;:)]');
    // "/api/v1" is optional: the gateway writes both forms.
    return [new RegExp(`\\b${method} (?:/api/v1)?${path}(?![\\w/{])`, 'g'), words];
  });

/** The text with each route the console has a control for named by that
 * control. Anything that is not a string comes back as it was. */
export function forPeople(text) {
  if (typeof text !== 'string' || !/\b(?:GET|PUT|POST|DELETE) \//.test(text)) return text;
  let out = text;
  for (const [re, words] of RULES) out = out.replace(re, words);
  return out;
}
