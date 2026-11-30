import test from "node:test";
import assert from "node:assert/strict";
import { accountResponse } from "../src/api.ts";

test("account bootstrap preserves JSON responses and API errors", async () => {
  assert.deepEqual(await accountResponse(Response.json({ user: null })), { user: null });
  await assert.rejects(accountResponse(Response.json({ message: "Session expired" }, { status: 401 })), /Session expired/);
});

test("HTML fallback and empty server errors show a user-facing connection message", async () => {
  for (const response of [new Response("<!doctype html><html></html>"), new Response("", { status: 500 })]) {
    await assert.rejects(accountResponse(response), /We couldn\'t load your account right now\. Check your connection and try again\./);
  }
});
