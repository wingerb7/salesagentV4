from __future__ import annotations


def create_tables(cursor):
    """Create the database tables if they do not already exist."""
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            normalized_name TEXT,
            industry TEXT,
            employee_count INTEGER,
            country TEXT,
            hq_city TEXT,
            founded_year INTEGER,
            website TEXT,
            linkedin_url TEXT,
            description TEXT,

            icp_qualified INTEGER DEFAULT 0,
            icp_score INTEGER,
            icp_checked_at TEXT,
            icp_segment TEXT,
            lookalike_score REAL,
            lookalike_reason TEXT,

            status TEXT DEFAULT 'new',

            last_signal_type TEXT,
            last_signal_at TEXT,
            signal_count INTEGER DEFAULT 0,

            last_contacted_at TEXT,
            last_email_subject TEXT,
            total_contacts_sent INTEGER DEFAULT 0,
            last_replied_at TEXT,
            notes TEXT,

            next_scan_at TEXT,
            scan_count INTEGER DEFAULT 0,
            days_in_universe INTEGER DEFAULT 0,
            tier2_sent_at TEXT,
            tier3_sent_at TEXT,

            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL REFERENCES companies(id),
            company_domain TEXT NOT NULL,

            signal_type TEXT NOT NULL,
            signal_summary TEXT NOT NULL,
            signal_source TEXT,
            signal_url TEXT,
            signal_date TEXT,
            detected_at TEXT DEFAULT (datetime('now')),

            signal_score INTEGER,
            signal_hash TEXT UNIQUE NOT NULL,

            status TEXT DEFAULT 'new',
            used_in_email_id INTEGER,
            meta TEXT,

            created_at TEXT DEFAULT (datetime('now'))
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL REFERENCES companies(id),
            company_domain TEXT NOT NULL,

            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            email TEXT UNIQUE,
            linkedin_url TEXT,

            job_title TEXT NOT NULL,
            seniority TEXT,

            priority_score INTEGER,
            signal_id INTEGER REFERENCES signals(id),

            status TEXT DEFAULT 'contact_found',
            unsubscribe_token TEXT UNIQUE,

            lusha_id TEXT UNIQUE,
            duplicate_flag INTEGER DEFAULT 0,

            found_via_lusha_at TEXT,
            updated_at TEXT DEFAULT (datetime('now'))
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS emails (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id INTEGER NOT NULL REFERENCES leads(id),
            company_id INTEGER NOT NULL REFERENCES companies(id),
            signal_id INTEGER REFERENCES signals(id),

            subject TEXT NOT NULL,
            body_text TEXT NOT NULL,
            sequence_step INTEGER DEFAULT 1,
            trigger_type TEXT,

            slack_ts TEXT,
            review_status TEXT DEFAULT 'pending',

            status TEXT DEFAULT 'draft',
            scheduled_at TEXT,
            sent_at TEXT,
            message_id TEXT UNIQUE,
            tracking_pixel TEXT UNIQUE,

            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email_id INTEGER NOT NULL REFERENCES emails(id),
            lead_id INTEGER NOT NULL REFERENCES leads(id),
            company_id INTEGER NOT NULL REFERENCES companies(id),

            event_type TEXT NOT NULL,
            occurred_at TEXT DEFAULT (datetime('now')),
            meta TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id INTEGER NOT NULL REFERENCES leads(id),
            company_id INTEGER NOT NULL REFERENCES companies(id),
            email_id INTEGER REFERENCES emails(id),

            raw_body TEXT NOT NULL,
            classification TEXT NOT NULL,
            sentiment TEXT,
            confidence REAL,

            message_id TEXT UNIQUE,

            slack_alerted INTEGER DEFAULT 0,
            received_at TEXT DEFAULT (datetime('now'))
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS unsubscribe_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id INTEGER NOT NULL REFERENCES leads(id),
            company_id INTEGER NOT NULL REFERENCES companies(id),
            token TEXT NOT NULL,

            method TEXT NOT NULL,
            unsubscribed_at TEXT DEFAULT (datetime('now'))
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS api_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            service TEXT NOT NULL,
            calls_today INTEGER DEFAULT 0,
            cost_today_eur REAL DEFAULT 0.0,
            date TEXT NOT NULL
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS resource_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            stage TEXT NOT NULL,
            operation TEXT NOT NULL,
            unit_type TEXT NOT NULL,
            units_used INTEGER NOT NULL DEFAULT 0,
            date TEXT NOT NULL,
            block_reason TEXT,
            metadata TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS prospecting_page_cursor (
            query_variant TEXT PRIMARY KEY,
            last_page INTEGER NOT NULL DEFAULT -1,
            updated_at TEXT DEFAULT (datetime('now'))
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS prospecting_query_variant_stats (
            query_variant TEXT PRIMARY KEY,
            times_run INTEGER NOT NULL DEFAULT 0,
            raw_results_total INTEGER NOT NULL DEFAULT 0,
            shortlisted_total INTEGER NOT NULL DEFAULT 0,
            accepted_total INTEGER NOT NULL DEFAULT 0,
            duplicates_total INTEGER NOT NULL DEFAULT 0,
            page_history_json TEXT NOT NULL DEFAULT '{}',
            bucket_history_json TEXT NOT NULL DEFAULT '{}',
            last_seen_run_id TEXT,
            last_seen_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS prospecting_backlog (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lusha_company_id TEXT,
            company_name TEXT,
            domain TEXT,
            source_cluster TEXT,
            country TEXT,
            industry TEXT,
            employee_count INTEGER,
            description TEXT,

            discovered_at TEXT DEFAULT (datetime('now')),
            last_seen_at TEXT DEFAULT (datetime('now')),
            discovery_run_id TEXT,

            icp_segment TEXT,
            segment_source TEXT,
            lookalike_score REAL,
            lookalike_score_band TEXT,

            discovery_status TEXT DEFAULT 'discovered',
            enrich_status TEXT DEFAULT 'pending',

            priority_score REAL DEFAULT 0.0,
            reject_reason TEXT,
            seen_count INTEGER DEFAULT 1,

            dedup_key TEXT UNIQUE NOT NULL,
            raw_search_json TEXT
        )
        """
    )


def create_indexes(cursor):
    """Create indexes for the database tables."""
    indexes = [
        "CREATE INDEX IF NOT EXISTS idx_companies_status ON companies(status)",
        "CREATE INDEX IF NOT EXISTS idx_companies_icp_segment ON companies(icp_segment)",
        "CREATE INDEX IF NOT EXISTS idx_companies_next_scan ON companies(next_scan_at)",
        "CREATE INDEX IF NOT EXISTS idx_companies_domain ON companies(domain)",
        "CREATE INDEX IF NOT EXISTS idx_signals_company ON signals(company_id)",
        "CREATE INDEX IF NOT EXISTS idx_signals_hash ON signals(signal_hash)",
        "CREATE INDEX IF NOT EXISTS idx_signals_status ON signals(status)",
        "CREATE INDEX IF NOT EXISTS idx_leads_company ON leads(company_id)",
        "CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status)",
        "CREATE INDEX IF NOT EXISTS idx_leads_email ON leads(email)",
        "CREATE INDEX IF NOT EXISTS idx_emails_lead ON emails(lead_id)",
        "CREATE INDEX IF NOT EXISTS idx_emails_status ON emails(status)",
        "CREATE INDEX IF NOT EXISTS idx_emails_scheduled ON emails(scheduled_at)",
        "CREATE INDEX IF NOT EXISTS idx_events_lead ON events(lead_id)",
        "CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type)",
        "CREATE INDEX IF NOT EXISTS idx_events_occurred ON events(occurred_at)",
        "CREATE INDEX IF NOT EXISTS idx_replies_classification ON replies(classification)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_replies_message_id ON replies(message_id)",
        "CREATE INDEX IF NOT EXISTS idx_api_usage_date ON api_usage(date)",
        "CREATE INDEX IF NOT EXISTS idx_resource_usage_date ON resource_usage(date)",
        "CREATE INDEX IF NOT EXISTS idx_resource_usage_provider ON resource_usage(provider)",
        "CREATE INDEX IF NOT EXISTS idx_resource_usage_stage ON resource_usage(stage)",
        "CREATE INDEX IF NOT EXISTS idx_resource_usage_operation ON resource_usage(operation)",
        "CREATE INDEX IF NOT EXISTS idx_backlog_status ON prospecting_backlog(discovery_status)",
        "CREATE INDEX IF NOT EXISTS idx_backlog_priority ON prospecting_backlog(priority_score)",
        "CREATE INDEX IF NOT EXISTS idx_backlog_run ON prospecting_backlog(discovery_run_id)",
    ]

    for index_sql in indexes:
        cursor.execute(index_sql)


def initialize_schema(conn):
    """Initialize the core schema and indexes."""
    cursor = conn.cursor()
    create_tables(cursor)
    create_indexes(cursor)
