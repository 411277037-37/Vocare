
CREATE TABLE IF NOT EXISTS memories (
    id SERIAL PRIMARY KEY,
    type TEXT NOT NULL,
    content TEXT NOT NULL,
    source_text TEXT NOT NULL,
    first_source_text TEXT NOT NULL,
    personalization INTEGER NOT NULL CHECK (personalization BETWEEN 0 AND 2),
    future_relevance INTEGER NOT NULL CHECK (future_relevance BETWEEN 0 AND 2),
    persistence INTEGER NOT NULL CHECK (persistence BETWEEN 0 AND 2),
    total_score INTEGER NOT NULL CHECK (total_score BETWEEN 0 AND 6),
    confidence TEXT NOT NULL CHECK (confidence IN ('high', 'medium', 'low')),
    content_confidence TEXT CHECK (content_confidence IN ('high', 'medium', 'low')),
    sensitive TEXT NOT NULL CHECK (sensitive IN ('none', 'health', 'family', 'financial')),
    frequency INTEGER NOT NULL DEFAULT 1 CHECK (frequency >= 1),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'expired')),
    relation TEXT NOT NULL DEFAULT 'new' CHECK (relation IN ('new', 'update', 'conflict')),
    supersedes INTEGER,
    expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (supersedes) REFERENCES memories(id)
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);

CREATE TABLE IF NOT EXISTS memory_embeddings (
    memory_id INTEGER PRIMARY KEY,
    content TEXT NOT NULL,
    embedding BYTEA NOT NULL,
    embedding_dim INTEGER NOT NULL CHECK (embedding_dim > 0),
    embedding_model TEXT NOT NULL,
    embedding_kind TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);

CREATE TABLE IF NOT EXISTS memory_reminder_links (
    memory_id INTEGER NOT NULL,
    reminder_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (memory_id, reminder_id),
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);

CREATE TABLE IF NOT EXISTS memory_retired_reminders (
    reminder_id INTEGER PRIMARY KEY, retired_at TEXT NOT NULL
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);

CREATE TABLE IF NOT EXISTS memory_photo_links (
    memory_id INTEGER NOT NULL,
    photo_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (memory_id, photo_id),
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS idx_memory_photo ON memory_photo_links(photo_id);

CREATE TABLE IF NOT EXISTS memory_outbox (
    turn_id TEXT PRIMARY KEY, user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
    observed_at TEXT NOT NULL, reminder_id INTEGER, reminder_operation TEXT,
    photo_id TEXT
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);

CREATE TABLE IF NOT EXISTS memory_settings (
    id INTEGER CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1))
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE, PRIMARY KEY(senior_id,id));

CREATE TABLE IF NOT EXISTS health_observations (
    id SERIAL PRIMARY KEY,
    memory_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    source_text TEXT NOT NULL,
    confidence TEXT NOT NULL CHECK (confidence IN ('high', 'medium', 'low')),
    state TEXT NOT NULL CHECK (state IN ('present', 'uncertain', 'absent', 'resolved', 'scheduled')),
    observed_at TEXT NOT NULL,
    created_at TEXT NOT NULL
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);

CREATE INDEX IF NOT EXISTS idx_health_observations_category_time
ON health_observations(category, observed_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS linucb_arms (
    user_id TEXT NOT NULL,
    action TEXT NOT NULL,
    a_matrix_json TEXT NOT NULL,
    b_vector_json TEXT NOT NULL,
    pull_count INTEGER NOT NULL DEFAULT 0,
    reward_sum DOUBLE PRECISION NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (senior_id, user_id, action)
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS personalization_interactions (
    id SERIAL PRIMARY KEY,
    user_id TEXT NOT NULL,
    action TEXT NOT NULL,
    context_json TEXT NOT NULL,
    context_vector_json TEXT NOT NULL,
    predicted_score DOUBLE PRECISION NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'selected'
        CHECK (delivery_status IN ('selected', 'delivered', 'abandoned')),
    reward INTEGER CHECK (reward IN (-1, 0, 1)),
    feedback_text TEXT,
    created_at TEXT NOT NULL,
    delivered_at TEXT,
    rewarded_at TEXT
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS idx_personalization_pending
ON personalization_interactions(user_id, delivery_status, reward, id DESC);

CREATE TABLE IF NOT EXISTS decision_traces (
    trace_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    turn_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    safety_rule_checked INTEGER NOT NULL DEFAULT 0,
    safety_rule_hit INTEGER NOT NULL DEFAULT 0,
    safety_rule_ids_json TEXT NOT NULL DEFAULT '[]',
    safety_source TEXT NOT NULL DEFAULT 'none',
    llm_safety_result TEXT NOT NULL DEFAULT 'not_run',
    safety_final_result TEXT NOT NULL DEFAULT 'not_run',
    safety_short_circuit INTEGER NOT NULL DEFAULT 0,

    router_proposed_route TEXT,
    route_guard_applied INTEGER NOT NULL DEFAULT 0,
    route_guard_type TEXT,
    route_guard_reason TEXT,
    final_route TEXT,

    proposed_capabilities_json TEXT NOT NULL DEFAULT '[]',
    allowed_capabilities_json TEXT NOT NULL DEFAULT '[]',
    final_capabilities_json TEXT NOT NULL DEFAULT '[]',
    proposed_tool TEXT,
    final_tool TEXT,

    validation_passed INTEGER,
    validation_reason_codes_json TEXT NOT NULL DEFAULT '[]',

    executor_started INTEGER NOT NULL DEFAULT 0,
    tool_executed INTEGER NOT NULL DEFAULT 0,
    tool_success INTEGER,
    tool_result_code TEXT,
    tool_operation_id TEXT,
    reminder_id INTEGER,
    deterministic_reply_used INTEGER NOT NULL DEFAULT 0,

    barge_in_occurred INTEGER NOT NULL DEFAULT 0,
    assistant_turn_delivered INTEGER NOT NULL DEFAULT 0,
    assistant_turn_cancelled INTEGER NOT NULL DEFAULT 0,
    turn_status TEXT NOT NULL DEFAULT 'in_progress' CHECK (
        turn_status IN (
            'in_progress', 'completed', 'blocked_by_safety',
            'cancelled_by_barge_in', 'validation_failed', 'tool_failed',
            'internal_error'
        )
    ),

    safety_ms DOUBLE PRECISION,
    planning_ms DOUBLE PRECISION,
    executor_ms DOUBLE PRECISION,
    total_decision_ms DOUBLE PRECISION
, senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE);
CREATE TABLE chat_turns (
 request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, message TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('processing','completed','uncertain')),
 result JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
 senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE,
 PRIMARY KEY(senior_id,request_id)
);
CREATE INDEX chat_turns_history ON chat_turns(senior_id,created_at DESC);
CREATE TABLE schedule_requests (
 request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,result JSONB NOT NULL,
 senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer REFERENCES public.seniors(id) ON DELETE CASCADE,
 PRIMARY KEY(senior_id,request_id)
);

ALTER TABLE memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE memories FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON memories USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE memory_embeddings ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_embeddings FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON memory_embeddings USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE memory_reminder_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_reminder_links FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON memory_reminder_links USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE memory_retired_reminders ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_retired_reminders FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON memory_retired_reminders USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE memory_photo_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_photo_links FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON memory_photo_links USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE memory_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_outbox FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON memory_outbox USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE memory_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_settings FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON memory_settings USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE health_observations ENABLE ROW LEVEL SECURITY;
ALTER TABLE health_observations FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON health_observations USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE linucb_arms ENABLE ROW LEVEL SECURITY;
ALTER TABLE linucb_arms FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON linucb_arms USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE personalization_interactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE personalization_interactions FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON personalization_interactions USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE decision_traces ENABLE ROW LEVEL SECURITY;
ALTER TABLE decision_traces FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON decision_traces USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE chat_turns ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_turns FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON chat_turns USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);

ALTER TABLE schedule_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE schedule_requests FORCE ROW LEVEL SECURITY;
CREATE POLICY senior_isolation ON schedule_requests USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer) WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer);
