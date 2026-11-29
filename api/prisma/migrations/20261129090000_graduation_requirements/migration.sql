-- CreateTable
CREATE TABLE "GraduationRequirement" (
    "id" TEXT NOT NULL,
    "catalogYear" TEXT NOT NULL,
    "scope" TEXT NOT NULL,
    "programSlug" TEXT NOT NULL DEFAULT '',
    "name" TEXT NOT NULL,
    "aliases" TEXT[] DEFAULT ARRAY[]::TEXT[],
    "parentId" TEXT NOT NULL DEFAULT '',
    "chooseKind" TEXT NOT NULL DEFAULT '',
    "chooseCount" DOUBLE PRECISION,
    "rule" TEXT NOT NULL DEFAULT '',
    "quotes" JSONB NOT NULL DEFAULT '[]',
    "coverage" TEXT NOT NULL DEFAULT '',
    "sourceUrl" TEXT NOT NULL DEFAULT '',

    CONSTRAINT "GraduationRequirement_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "GraduationRequirementCourse" (
    "id" SERIAL NOT NULL,
    "requirementId" TEXT NOT NULL,
    "courseCode" TEXT NOT NULL,
    "termId" TEXT NOT NULL DEFAULT '',
    "sectionNumbers" TEXT[] DEFAULT ARRAY[]::TEXT[],
    "source" TEXT NOT NULL,
    "excluded" BOOLEAN NOT NULL DEFAULT false,

    CONSTRAINT "GraduationRequirementCourse_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE INDEX "GraduationRequirement_catalogYear_scope_programSlug_idx" ON "GraduationRequirement"("catalogYear", "scope", "programSlug");

-- CreateIndex
CREATE INDEX "GraduationRequirementCourse_courseCode_idx" ON "GraduationRequirementCourse"("courseCode");

-- CreateIndex
CREATE INDEX "GraduationRequirementCourse_requirementId_termId_idx" ON "GraduationRequirementCourse"("requirementId", "termId");

-- CreateIndex
CREATE UNIQUE INDEX "GraduationRequirementCourse_requirementId_courseCode_termId_key" ON "GraduationRequirementCourse"("requirementId", "courseCode", "termId", "sectionNumbers", "source");

-- AddForeignKey
ALTER TABLE "GraduationRequirementCourse" ADD CONSTRAINT "GraduationRequirementCourse_requirementId_fkey" FOREIGN KEY ("requirementId") REFERENCES "GraduationRequirement"("id") ON DELETE CASCADE ON UPDATE CASCADE;

