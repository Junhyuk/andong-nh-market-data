// Ship two modules as before. Only ISO dates enter the Worker, never a network lookup.
import {readFileSync} from "node:fs";
import calendar from "../auction-closures.json" with {type:"json"};

const source = name => readFileSync(new URL(name, import.meta.url), "utf8");
const directive = 'import calendar from "../auction-closures.json" with {type:"json"};';
export function buildModules(input = calendar) {
  const worker = source("worker.mjs");
  if (worker.split(directive).length !== 2 || input.market !== "adnacf.co.kr")
    throw new Error("Expected NH calendar import and market");
  const dates = input.notices.flatMap(item => item.dates);
  if (dates.some(day => typeof day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(day)
      || new Date(day).toISOString().slice(0,10) !== day) || new Set(dates).size !== dates.length)
    throw new Error("Invalid NH closure date");
  const inline = "const calendar=" + JSON.stringify({notices:[{dates:dates.sort()}]}) + ";";
  return [
    {name:"timer.mjs", contents:source("timer.mjs")},
    {name:"worker.mjs", contents:worker.replace(directive,inline)}
  ];
}
