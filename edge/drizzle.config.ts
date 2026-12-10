// drizzle-kit reads the PostgreSQL schema and writes the SQL migration into drizzle/. It needs no database to generate.
import { defineConfig } from "drizzle-kit";

export default defineConfig({
  dialect: "postgresql",
  schema: "./src/pg_schema.ts",
  out: "./drizzle",
});
