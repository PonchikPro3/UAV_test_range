-- Synthetic catalog used by init --demo.
INSERT INTO organization VALUES ('ORG-1', 'Учебная организация', '0000000000');
INSERT INTO user_account VALUES
    ('CLIENT-1', 'ORG-1', 'requester', 'REQUESTER'),
    ('OP-1', NULL, 'operator', 'OPERATOR'),
    ('DSP-1', NULL, 'dispatcher', 'DISPATCHER'),
    ('ENG-1', NULL, 'engineer', 'ENGINEER');
INSERT INTO aircraft VALUES
    ('UAV-01', 'ORG-1', 'SER-01', 'Учебный аппарат'),
    ('UAV-02', 'ORG-1', 'SER-02', 'Учебный аппарат'),
    ('UAV-03', 'ORG-1', 'SER-03', 'Учебный аппарат'),
    ('UAV-04', 'ORG-1', 'SER-04', 'Учебный аппарат'),
    ('UAV-05', 'ORG-1', 'SER-05', 'Учебный аппарат'),
    ('UAV-06', 'ORG-1', 'SER-06', 'Учебный аппарат');
INSERT INTO scenario VALUES
    ('STANDARD', 'Учебная проверка ограничений', 0, 120, 15, 20),
    ('NEIGHBOR', 'Несовместимый учебный сценарий', 1, 120, 15, 20);
INSERT INTO checklist_requirement VALUES
    ('STANDARD', 'PILOT'), ('STANDARD', 'PROGRAM'), ('STANDARD', 'CHECKLIST'),
    ('NEIGHBOR', 'PILOT'), ('NEIGHBOR', 'PROGRAM'), ('NEIGHBOR', 'CHECKLIST');
INSERT INTO zone VALUES
    ('A', 'Зона A', 0, 100, 0, 100),
    ('B', 'Зона B', 0, 100, 0, 100),
    ('C', 'Зона C', 0, 100, 0, 100);
INSERT INTO zone_neighbor VALUES ('A', 'B');
