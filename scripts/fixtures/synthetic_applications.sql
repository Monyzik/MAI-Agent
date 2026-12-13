-- Load into mai_agent on the isolated application test stand.
BEGIN;

INSERT INTO applicants (id, full_name, date_of_birth, contact)
VALUES
    ('00000000-0000-4000-8000-000000000011', 'Synthetic applicant 1', NULL, NULL),
    ('00000000-0000-4000-8000-000000000012', 'Synthetic applicant 2', NULL, NULL)
ON CONFLICT (id) DO UPDATE SET
    full_name = EXCLUDED.full_name,
    date_of_birth = EXCLUDED.date_of_birth,
    contact = EXCLUDED.contact;

INSERT INTO applications (id, applicant_id, program_code, program_name, form, status)
VALUES
    ('00000000-0000-4000-8000-000000000001', '00000000-0000-4000-8000-000000000011',
     '01.03.01', 'Synthetic program 1', 'budget', 'new'),
    ('00000000-0000-4000-8000-000000000002', '00000000-0000-4000-8000-000000000012',
     '09.03.01', 'Synthetic program 2', 'paid', 'accepted')
ON CONFLICT (id) DO UPDATE SET
    applicant_id = EXCLUDED.applicant_id,
    program_code = EXCLUDED.program_code,
    program_name = EXCLUDED.program_name,
    form = EXCLUDED.form,
    status = EXCLUDED.status;

COMMIT;
