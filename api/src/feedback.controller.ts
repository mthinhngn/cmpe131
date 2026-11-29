import { BadRequestException, Body, Controller, Get, Headers, Param, Post, UseGuards } from "@nestjs/common";
import { AuthOriginGuard } from "./auth/auth.controller";
import { AuthService } from "./auth/auth.service";
import { PrismaService } from "./prisma/prisma.service";

type FeedbackBody = { courseCode?: unknown; rating?: unknown; comment?: unknown };

const cleanCode = (value: string) => value.trim().toUpperCase().replace(/\s+/g, " ");
const validCode = (code: string) => code.length > 0 && code.length <= 20 && /^[A-Z0-9 ]+$/.test(code);
const publicItem = (row: { id: number; rating: number; comment: string; authorName: string; createdAt: Date }) =>
  ({ id: row.id, rating: row.rating, comment: row.comment, authorName: row.authorName, createdAt: row.createdAt });

@Controller("feedback")
export class FeedbackController {
  constructor(private readonly db: PrismaService, private readonly auth: AuthService) {}

  @Get(":courseCode")
  async list(@Param("courseCode") courseCode: string) {
    const code = cleanCode(courseCode);
    if (!validCode(code)) throw new BadRequestException("A valid course code is required.");
    const [stats, rows] = await Promise.all([
      this.db.courseFeedback.aggregate({ where: { courseCode: code }, _count: { _all: true }, _avg: { rating: true } }),
      this.db.courseFeedback.findMany({ where: { courseCode: code }, orderBy: [{ createdAt: "desc" }, { id: "desc" }], take: 50 }),
    ]);
    return { courseCode: code, count: stats._count._all, average: stats._avg.rating, items: rows.map(publicItem) };
  }

  @Post()
  @UseGuards(AuthOriginGuard)
  async create(@Headers("cookie") cookie: unknown, @Body() body: FeedbackBody) {
    const user = await this.auth.requireUser(cookie);
    const courseCode = cleanCode(typeof body.courseCode === "string" ? body.courseCode : "");
    const comment = (typeof body.comment === "string" ? body.comment : "").trim();
    const rating = body.rating;
    if (!validCode(courseCode)) throw new BadRequestException("A valid course code is required.");
    if (typeof rating !== "number" || !Number.isInteger(rating) || rating < 1 || rating > 5) throw new BadRequestException("Rating must be a whole number from 1 to 5.");
    if (comment.length < 3 || comment.length > 500) throw new BadRequestException("Comment must be 3 to 500 characters.");
    const saved = await this.db.courseFeedback.upsert({
      where: { courseCode_userId: { courseCode, userId: user.id } },
      update: { rating, comment },
      create: { courseCode, userId: user.id, rating, comment },
    });
    return publicItem(saved);
  }
}