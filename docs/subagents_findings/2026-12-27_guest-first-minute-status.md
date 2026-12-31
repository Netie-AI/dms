# Guest first-minute status + schema questions

**Keywords:** verification badge, AnswerStatus, AI_SQL_RAN, confidence, verified, checked, unsure, schema questions, TryAskQuestions, guest demo
**Main idea:** One chip combines serving badge and calibration. Weaker confidence lowers the chip. Calibration never raises AI_SQL_RAN / L2 to verified. Guest questions prefer API suggestions, then ontology measures, then schema names that look like measures (not year, code, or rate).

Backend: AI_SQL_RAN is model SQL that ran, unvalidated. verified = VQ rerun / L0 / source-total match. checked = second SQL agreed + checker. unsure = everything else. UI only. Not PASS.
