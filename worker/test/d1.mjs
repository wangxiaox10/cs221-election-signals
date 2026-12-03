// A D1 test double backed by node:sqlite (Node 22.5+), with the real migrations applied. It covers
// the subset of the D1 API the Worker uses: prepare().bind().first() / .run() / .all().
import { DatabaseSync } from "node:sqlite";
import { readFileSync, readdirSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const MIGRATIONS = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "migrations");

// `hooks.before(sql, params)` runs just before each statement executes and may be async: tests use it
// to make another request's write land at an exact point, e.g. between two statements of a signup.
export function makeD1(hooks = {}) {
  const db = new DatabaseSync(":memory:");
  for (const f of readdirSync(MIGRATIONS).filter((n) => n.endsWith(".sql")).sort()) {
    db.exec(readFileSync(join(MIGRATIONS, f), "utf8"));
  }
  const before = async (sql, params) => { if (hooks.before) await hooks.before(sql, params); };
  const stmt = (sql, params = []) => ({
    bind: (...p) => stmt(sql, p),
    first: async () => { await before(sql, params); return db.prepare(sql).get(...params) ?? null; },
    all: async () => { await before(sql, params); return { results: db.prepare(sql).all(...params), success: true }; },
    run: async () => {
      await before(sql, params);
      const r = db.prepare(sql).run(...params);
      return { success: true, meta: { changes: Number(r.changes) } };
    },
  });
  return { prepare: (sql) => stmt(sql), raw: db };
}
