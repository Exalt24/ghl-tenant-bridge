// Compares the Drizzle table descriptions in src/schema.ts with the SQL in schema.sql. The SQL is applied to a real SQLite
// database and read back through PRAGMAs, so the comparison is against what SQLite built, not against a regex of the text.
import { DatabaseSync } from "node:sqlite";
import { getTableConfig } from "drizzle-orm/sqlite-core";
import { inbox, deliveries, INBOX_STATES } from "../src/schema.ts";

const TABLES = [inbox, deliveries];

export function diffSchema(schemaSql, tables = TABLES, states = INBOX_STATES) {
  const diffs = [];
  const db = new DatabaseSync(":memory:");
  db.exec(schemaSql);
  for (const table of tables) {
    const cfg = getTableConfig(table);
    const t = cfg.name;
    const sqlCols = db.prepare(`PRAGMA table_info(${t})`).all();
    const sqlByName = new Map(sqlCols.map((c) => [c.name, c]));
    const drizzleNames = cfg.columns.map((c) => c.name);
    for (const name of drizzleNames) if (!sqlByName.has(name)) diffs.push(`${t}.${name}: in Drizzle, not in schema.sql`);
    for (const name of sqlByName.keys()) if (!drizzleNames.includes(name)) diffs.push(`${t}.${name}: in schema.sql, not in Drizzle`);
    for (const col of cfg.columns) {
      const s = sqlByName.get(col.name);
      if (!s) continue;
      if (col.getSQLType().toUpperCase() !== s.type.toUpperCase()) diffs.push(`${t}.${col.name}: type ${col.getSQLType()} vs ${s.type}`);
      const pk = s.pk > 0;
      const drizzlePk = col.primary || cfg.primaryKeys.some((k) => k.columns.some((kc) => kc.name === col.name));
      if (pk !== drizzlePk) diffs.push(`${t}.${col.name}: primary key ${drizzlePk} vs ${pk}`);
      // SQLite reports a single text PRIMARY KEY column as nullable unless NOT NULL is written, so a key counts as not null on both sides.
      if ((col.notNull || drizzlePk) !== (s.notnull === 1 || pk)) diffs.push(`${t}.${col.name}: not null ${col.notNull} vs ${s.notnull === 1}`);
      const sqlDefault = s.dflt_value === null ? undefined : s.dflt_value.replace(/^'(.*)'$/, "$1");
      const drizzleDefault = col.hasDefault && col.default !== undefined ? String(col.default) : undefined;
      if (sqlDefault !== drizzleDefault) diffs.push(`${t}.${col.name}: default ${drizzleDefault} vs ${sqlDefault}`);
    }
    // Composite key order matters: it is the index the table is read by.
    const sqlKey = sqlCols.filter((c) => c.pk > 0).sort((a, b) => a.pk - b.pk).map((c) => c.name);
    const drizzleKey = cfg.primaryKeys.length ? cfg.primaryKeys[0].columns.map((c) => c.name) : cfg.columns.filter((c) => c.primary).map((c) => c.name);
    if (sqlKey.join() !== drizzleKey.join()) diffs.push(`${t}: primary key columns ${drizzleKey} vs ${sqlKey}`);
    // Named indexes (created with CREATE INDEX; the automatic key index has origin 'pk').
    const sqlIdx = db.prepare(`PRAGMA index_list(${t})`).all().filter((i) => i.origin === "c");
    const sqlIdxMap = new Map(sqlIdx.map((i) => [i.name, db.prepare(`PRAGMA index_info(${i.name})`).all().sort((a, b) => a.seqno - b.seqno).map((c) => c.name)]));
    const drizzleIdxMap = new Map(cfg.indexes.map((i) => [i.config.name, i.config.columns.map((c) => c.name)]));
    for (const [name, cols] of drizzleIdxMap) {
      if (!sqlIdxMap.has(name)) diffs.push(`${t}: index ${name} in Drizzle, not in schema.sql`);
      else if (sqlIdxMap.get(name).join() !== cols.join()) diffs.push(`${t}: index ${name} columns ${cols} vs ${sqlIdxMap.get(name)}`);
      if (sqlIdx.find((i) => i.name === name)?.unique) diffs.push(`${t}: index ${name} is unique in schema.sql`);
    }
    for (const name of sqlIdxMap.keys()) if (!drizzleIdxMap.has(name)) diffs.push(`${t}: index ${name} in schema.sql, not in Drizzle`);
  }
  // The state check: the values schema.sql allows must equal the enum Drizzle knows, in both directions.
  const create = db.prepare(`SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'inbox'`).get().sql;
  const m = /CHECK\s*\(\s*state\s+IN\s*\(([^)]*)\)\s*\)/i.exec(create);
  const sqlStates = m ? [...m[1].matchAll(/'([^']*)'/g)].map((x) => x[1]) : [];
  if ([...sqlStates].sort().join() !== [...states].sort().join()) diffs.push(`inbox.state check: ${[...states]} vs ${sqlStates}`);
  const checkNames = getTableConfig(inbox).checks.map((c) => c.name);
  if (!checkNames.includes("inbox_state_check")) diffs.push("inbox: Drizzle has no state check");
  db.close();
  return diffs;
}
