/*
  Warnings:

  - A unique constraint covering the columns `[courseCode,userId]` on the table `CourseFeedback` will be added. If there are existing duplicate values, this will fail.

*/
-- AlterTable
ALTER TABLE "CourseFeedback" ADD COLUMN     "userId" TEXT;

-- CreateIndex
CREATE UNIQUE INDEX "CourseFeedback_courseCode_userId_key" ON "CourseFeedback"("courseCode", "userId");
