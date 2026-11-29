import { BadRequestException, Body, Controller, Get, Param, Post } from "@nestjs/common";
import { PrismaService } from "./prisma/prisma.service";

type FeedbackBody = { courseCode?: unknown; rating?: unknown; comment?: unknown };

const cleanCode = (value: string) => value.trim().toUpperCase().replace(/\s+/g, " ");
const validCode = (code: string) => code.length > 0 && code.length <= 20 && /^[A-Z0-9 ]+$/.test(code);

@Controller("feedback")
export class FeedbackController {
  constructor(private readonly db: PrismaService) {}

  @Get(":courseCode")
  async list(@Param("courseCode") courseCode: string) {
    const code = cleanCode(courseCode);
    if (!validCode(code)) throw new BadRequestException("A valid course code is required.");
    const [stats, items] = await Promise.all([
      this.db.courseFeedback.aggregate({ where: { courseCode: code }, _count: { _all: true }, _avg: { rating: true } }),
      this.db.courseFeedback.findMany({ where: { courseCode: code }, orderBy: [{ createdAt: "desc" }, { id: "desc" }], take: 50 }),
    ]);
    return { courseCode: code, count: stats._count._all, average: stats._avg.rating, items };
  }

  @Post()
  async create(@Body() body: FeedbackBody) {
    const courseCode = cleanCode(typeof body.courseCode === "string" ? body.courseCode : "");
    const comment = (typeof body.comment === "string" ? body.comment : "").trim();
    const rating = body.rating;
    if (!validCode(courseCode)) throw new BadRequestException("A valid course code is required.");
    if (typeof rating !== "number" || !Number.isInteger(rating) || rating < 1 || rating > 5) throw new BadRequestException("Rating must be a whole number from 1 to 5.");
    if (comment.length < 3 || comment.length > 500) throw new BadRequestException("Comment must be 3 to 500 characters.");
    return this.db.courseFeedback.create({ data: { courseCode, rating, comment } });
  }
}