import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(
  new URL("../src/resolve/static/workspace_suggestions.js", import.meta.url),
  "utf8",
);
const context = vm.createContext({});
vm.runInContext(source, context);

test("suggestions contain only IDs supplied for their workspace", () => {
  const northstar = context.resolveWorkspaceSuggestions(
    [{ id: "L-NS-1001" }, { id: "L-NS-1002" }],
    [{ id: "CRM-NS-001", lead_id: "L-NS-1001" }],
    [{ id: "L-NS-1001", outcome: "fit" }, { id: "L-NS-1002", outcome: "not_fit" }],
  );
  const harbor = context.resolveWorkspaceSuggestions(
    [{ id: "L-HC-2001" }, { id: "L-HC-2002" }],
    [{ id: "CRM-HC-001", lead_id: "L-HC-2001" }],
    [{ id: "L-HC-2001", outcome: "fit" }, { id: "L-HC-2002", outcome: "not_fit" }],
  );

  assert.match(northstar[0], /L-NS-1001/);
  assert.equal(northstar[1], "Why is L-NS-1002 not a fit?");
  assert.match(northstar[2], /CRM-NS-001/);
  assert.doesNotMatch(northstar.join(" "), /L-HC-|CRM-HC-/);
  assert.match(harbor[0], /L-HC-2001/);
  assert.equal(harbor[1], "Why is L-HC-2002 not a fit?");
  assert.match(harbor[2], /CRM-HC-001/);
  assert.doesNotMatch(harbor.join(" "), /L-NS-|CRM-NS-/);
});
