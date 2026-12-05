// A throwaway schema in a test Postgres (TEST_PG_URL), laid out as datasim's tables: each row is
// its lookup columns plus the record in `doc`. Tests seed one, start the server on it, and drop
// it afterwards. Without TEST_PG_URL the tests that need it are skipped.
import { spawn } from "node:child_process";
import pg from "pg";

export const TEST_PG_URL = process.env.TEST_PG_URL || "";
const NUMERIC = new Set(["start_ms", "end_ms", "start_time", "recordings"]);

// tables: { tableName: [ { column: value, ..., doc: {...} } ] }, columns taken from the rows, or
// { tableName: { columns: [...], rows: [...] } } to name columns an empty table still needs.
export async function seedSchema(schema, tables) {
  const client = new pg.Client({ connectionString: TEST_PG_URL });
  await client.connect();
  try {
    await client.query(`DROP SCHEMA IF EXISTS ${schema} CASCADE; CREATE SCHEMA ${schema}`);
    for (const [name, spec] of Object.entries(tables)) {
      const rows = Array.isArray(spec) ? spec : spec.rows;
      const cols = [...new Set([...(spec.columns || []), ...rows.flatMap((r) => Object.keys(r))])];
      if (!cols.includes("doc")) cols.push("doc");
      const type = (c) => (c === "doc" ? "jsonb" : NUMERIC.has(c) ? "bigint" : "text");
      await client.query(`CREATE TABLE ${schema}.${name} (${cols.map((c) => `${c} ${type(c)}`).join(", ")})`);
      for (const r of rows)
        await client.query(`INSERT INTO ${schema}.${name} (${cols.join(", ")}) VALUES (${cols.map((_, i) => `$${i + 1}`).join(", ")})`,
          cols.map((c) => (c === "doc" ? JSON.stringify(r[c] ?? {}) : r[c] ?? null)));
    }
  } finally {
    await client.end();
  }
}

export async function dropSchema(schema) {
  const client = new pg.Client({ connectionString: TEST_PG_URL });
  await client.connect();
  await client.query(`DROP SCHEMA IF EXISTS ${schema} CASCADE`);
  await client.end();
}

// The server on `port`, reading the demo database at TEST_PG_URL with these schema settings.
export function startServer(root, port, env) {
  return new Promise((resolve, reject) => {
    const p = spawn(process.execPath, ["src/server.mjs"], {
      cwd: root, env: { ...process.env, PORT: String(port), HOST: "127.0.0.1", SOLIS_DATA_PG_URL: TEST_PG_URL, ...env },
    });
    p.stdout.on("data", (d) => String(d).includes("ready at") && resolve(p));
    p.stderr.on("data", (d) => process.stderr.write(d));
    p.on("exit", (c) => reject(new Error(`server exited ${c}`)));
  });
}
