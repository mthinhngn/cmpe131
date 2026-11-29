import assert from "node:assert/strict";
import { test } from "node:test";
import { BadRequestException, UnauthorizedException } from "@nestjs/common";
import { FeedbackController } from "../src/feedback.controller";

type Row = { id: number; courseCode: string; userId: string | null; rating: number; comment: string; authorName: string; createdAt: Date };

function setup() {
  const rows: Row[] = [];
  let nextId = 1;
  const db = {
    courseFeedback: {
      aggregate: async ({ where }: any) => {
        const mine = rows.filter(r => r.courseCode === where.courseCode);
        const sum = mine.reduce((total, r) => total + r.rating, 0);
        return { _count: { _all: mine.length }, _avg: { rating: mine.length ? sum / mine.length : null } };
      },
      findMany: async ({ where, take }: any) =>
        rows.filter(r => r.courseCode === where.courseCode).sort((a, b) => b.id - a.id).slice(0, take),
      upsert: async ({ where, update, create }: any) => {
        const key = where.courseCode_userId;
        const existing = rows.find(r => r.courseCode === key.courseCode && r.userId === key.userId);
        if (existing) { Object.assign(existing, update); return existing; }
        const row: Row = { id: nextId++, authorName: "Student", createdAt: new Date(), ...create };
        rows.push(row);
        return row;
      },
    },
  };
  const auth = {
    requireUser: async (cookie: unknown) => {
      if (typeof cookie !== "string" || !cookie.includes("cr_session=")) throw new UnauthorizedException("Sign in required.");
      return { id: cookie.split("cr_session=")[1] };
    },
  };
  const seed = (rating: number, courseCode = "CMPE 131") => {
    rows.push({ id: nextId++, courseCode, userId: `seed-${nextId}`, rating, comment: "seeded review", authorName: "Student", createdAt: new Date() });
  };
  return { rows, seed, controller: new FeedbackController(db as any, auth as any) };
}

const signedIn = "cr_session=user-1";
const good = { courseCode: "CMPE 131", rating: 4, comment: "Clear projects." };

test("rating must be a whole number from 1 to 5", async () => {
  const { controller, rows } = setup();
  for (const rating of [0, 6, 4.5, "5", true, null, undefined]) {
    await assert.rejects(controller.create(signedIn, { ...good, rating }), BadRequestException);
  }
  assert.equal(rows.length, 0);
});

test("comment must be 3 to 500 characters", async () => {
  const { controller, rows } = setup();
  for (const comment of ["", "  ", "ab", "x".repeat(501), 42]) {
    await assert.rejects(controller.create(signedIn, { ...good, comment }), BadRequestException);
  }
  assert.equal(rows.length, 0);
});

test("a signed-in user can submit and the review is listed without the user id", async () => {
  const { controller } = setup();
  const saved = await controller.create(signedIn, good);
  assert.equal(saved.rating, 4);
  assert.equal("userId" in saved, false);
  const listed = await controller.list("cmpe 131");
  assert.equal(listed.count, 1);
  assert.equal(listed.average, 4);
  assert.equal("userId" in listed.items[0], false);
});

test("submitting without signing in is rejected and saves nothing", async () => {
  const { controller, rows } = setup();
  await assert.rejects(controller.create(undefined, good), UnauthorizedException);
  await assert.rejects(controller.create("theme=dark", good), UnauthorizedException);
  assert.equal(rows.length, 0);
});

test("the same user submitting again edits their review instead of adding another", async () => {
  const { controller } = setup();
  await controller.create(signedIn, good);
  await controller.create(signedIn, { ...good, rating: 2, comment: "Changed my mind." });
  const listed = await controller.list("CMPE 131");
  assert.equal(listed.count, 1);
  assert.equal(listed.average, 2);
});

test("count and average cover every review even though only the newest 50 are listed", async () => {
  const { controller, seed } = setup();
  for (let i = 0; i < 5; i++) seed(1);   // oldest five reviews
  for (let i = 0; i < 50; i++) seed(5);  // newest fifty reviews
  const listed = await controller.list("CMPE 131");
  assert.equal(listed.count, 55);
  assert.equal(listed.items.length, 50);
  assert.ok(Math.abs((listed.average ?? 0) - 255 / 55) < 1e-9);
  assert.ok(listed.items.every(item => item.rating === 5));
});