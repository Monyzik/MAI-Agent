-- Load into mai_agent on an isolated test stand.
BEGIN;

INSERT INTO applicants (id, full_name)
VALUES
    ('00000000-0000-4000-8000-000000110001', 'Task11 synthetic record A'),
    ('00000000-0000-4000-8000-000000110002', 'Task11 synthetic record B'),
    ('00000000-0000-4000-8000-000000110003', 'Task11 synthetic record C')
ON CONFLICT (id) DO UPDATE SET full_name = EXCLUDED.full_name;

INSERT INTO ege_scores (applicant_id, subject, year, score)
VALUES
    ('00000000-0000-4000-8000-000000110001', 'task11-summary-test', 2025, 70),
    ('00000000-0000-4000-8000-000000110002', 'task11-summary-test', 2025, 90),
    ('00000000-0000-4000-8000-000000110003', 'task11-summary-test', 2024, 72)
ON CONFLICT (applicant_id, subject, year) DO UPDATE SET score = EXCLUDED.score;

COMMIT;
