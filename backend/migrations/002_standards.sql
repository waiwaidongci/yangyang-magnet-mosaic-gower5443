-- 复拣台实物标样：最少选样计划、标样台账、报损、签验与退回复检队列。
-- 时间语义：damage_reports.damaged_at 为实际损坏时间（晚到记录也按它追查），
-- reported_at 为登记时间；inspection_signs.signed_at 为当场比对签验时间。

CREATE TABLE standard_plans (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    created_by uuid REFERENCES users(id),
    status text NOT NULL CHECK (status IN ('ready','blocked')),
    pending_scope text NOT NULL DEFAULT 'manual_sort'
        CHECK (pending_scope IN ('manual_sort','explicit')),
    pending_piece_ids jsonb NOT NULL CHECK (jsonb_typeof(pending_piece_ids) = 'array'),
    required_per_piece integer NOT NULL DEFAULT 2 CHECK (required_per_piece BETWEEN 1 AND 10),
    cut_distance double precision NOT NULL,
    minimum_standard_count integer NOT NULL DEFAULT 0 CHECK (minimum_standard_count >= 0),
    feasible boolean NOT NULL,
    analysis jsonb NOT NULL,
    note text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX standard_plans_run ON standard_plans (run_id, created_at DESC, id DESC);

-- 物理标样台账：同一次获批分群中，一块拟合件对应唯一一条物理标样记录。
CREATE TABLE standard_samples (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    piece_id text NOT NULL,
    family_code text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, piece_id)
);
CREATE INDEX standard_samples_run_family ON standard_samples (run_id, family_code);
CREATE INDEX standard_samples_dataset_piece ON standard_samples (dataset_id, piece_id);

-- 计划借用清单：selected 为最少选样结果，supplemental 为事后补借（须重新比过）。
CREATE TABLE standard_plan_items (
    plan_id uuid NOT NULL REFERENCES standard_plans(id) ON DELETE CASCADE,
    standard_id uuid NOT NULL REFERENCES standard_samples(id),
    origin text NOT NULL CHECK (origin IN ('selected','supplemental')),
    added_by uuid REFERENCES users(id),
    added_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (plan_id, standard_id)
);
CREATE INDEX standard_plan_items_standard ON standard_plan_items (standard_id);

CREATE TABLE damage_reports (
    id uuid PRIMARY KEY,
    standard_id uuid NOT NULL REFERENCES standard_samples(id),
    reporter_id uuid REFERENCES users(id),
    damaged_at timestamptz NOT NULL,
    reported_at timestamptz NOT NULL DEFAULT now(),
    note text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX damage_reports_standard_time ON damage_reports (standard_id, damaged_at);

CREATE TABLE inspection_signs (
    id uuid PRIMARY KEY,
    plan_id uuid NOT NULL REFERENCES standard_plans(id),
    run_id uuid NOT NULL REFERENCES runs(id),
    inspector_id uuid REFERENCES users(id),
    signed_at timestamptz NOT NULL DEFAULT now(),
    status text NOT NULL CHECK (status IN ('retained','partially_returned','returned')),
    note text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX inspection_signs_plan ON inspection_signs (plan_id, created_at DESC, id DESC);
CREATE INDEX inspection_signs_run ON inspection_signs (run_id);

-- 签验当场记下的比对：哪件待检件、比过哪块合格标样、距离与是否在距离线内。
CREATE TABLE sign_comparisons (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sign_id uuid NOT NULL REFERENCES inspection_signs(id) ON DELETE CASCADE,
    piece_id text NOT NULL,
    standard_id uuid NOT NULL REFERENCES standard_samples(id),
    family_code text NOT NULL,
    distance double precision NOT NULL,
    within_line boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (sign_id, piece_id, standard_id)
);
CREATE INDEX sign_comparisons_standard ON sign_comparisons (standard_id);
CREATE INDEX sign_comparisons_piece ON sign_comparisons (piece_id);

-- 每件待检件在每张原签上的历史判定（按签验当时的完好数）。
CREATE TABLE sign_piece_results (
    sign_id uuid NOT NULL REFERENCES inspection_signs(id) ON DELETE CASCADE,
    piece_id text NOT NULL,
    verdict text NOT NULL CHECK (verdict IN ('retained','returned')),
    compared_count integer NOT NULL CHECK (compared_count >= 1),
    intact_at_sign_count integer NOT NULL CHECK (intact_at_sign_count >= 0),
    required integer NOT NULL CHECK (required BETWEEN 1 AND 10),
    evaluated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (sign_id, piece_id)
);

-- 退回复检队列：原签不满足两块当时完好的待检件进入；新签复验通过后注销。
CREATE TABLE recheck_queue (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plan_id uuid NOT NULL REFERENCES standard_plans(id),
    run_id uuid NOT NULL REFERENCES runs(id),
    piece_id text NOT NULL,
    source_sign_id uuid NOT NULL REFERENCES inspection_signs(id),
    reason text NOT NULL DEFAULT 'fewer_than_two_intact_standards_at_sign_time',
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','resolved')),
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    UNIQUE (source_sign_id, piece_id)
);
CREATE INDEX recheck_queue_status ON recheck_queue (status, created_at DESC, id DESC);
CREATE INDEX recheck_queue_piece_status ON recheck_queue (piece_id, status);
