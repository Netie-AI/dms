# Guest first-minute status + schema questions

**Keywords:** verification badge, AnswerStatus, CalibrationOnAnswer, AI_SQL_RAN, not checked, verified, DMS-CALIB-01, schema questions, TryAskQuestions, guest demo
**Main idea:** One serving chip per answer. `AnswerStatus` is a mapped union with one literal label per `BadgeKind`, so "AI SQL, not checked" and "verified" cannot exist on one value. Calibration cannot type as `verified` on `UncheckedKind`. Guest chips come from loaded ontology/tree names, not SUGGESTED_QUESTIONS.

AnswerMessage used to render Badge (AI_SQL_RAN = "AI SQL, not checked") beside ConfidenceBadge (calibration "verified"). Serving badge wins. Questions are context from schema, not a domain pack. UI only. Not PASS.
