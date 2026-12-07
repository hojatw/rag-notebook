"""Config layering tests: defaults <- TOML file <- env vars."""
import app.config as cfg


def test_defaults_match_the_previously_hardcoded_values(tmp_path, monkeypatch):
    """The dataclass defaults must equal the old hardcoded constants exactly —
    this is the behavior-preserving contract for the config refactor."""
    # Point at a non-existent file so a stray cwd config.toml can't pollute.
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(tmp_path / "absent.toml"))
    c = cfg.load_config()

    assert c.retrieval.vector_weight == 0.7
    assert c.retrieval.keyword_weight == 0.3
    assert c.retrieval.rerank_weight == 0.8
    assert c.retrieval.rerank_base_weight == 0.2
    assert c.retrieval.low_confidence_threshold == 0.25
    assert c.retrieval.candidate_pool_size == 20
    assert c.retrieval.final_chunk_count == 6
    assert c.retrieval.fallback_max_chunks == 2000
    assert c.retrieval.rerank_outlier_min_score == 0.9
    assert c.retrieval.rerank_outlier_min_hybrid_rank == 10

    assert c.chunking.latin_target_chars == 800
    assert c.chunking.cjk_target_chars == 400
    assert c.chunking.overlap_sentences == 1

    assert c.embedding.batch_size == 64
    assert c.embedding.max_concurrency == 4

    assert c.domain_policy.max_hints == 50
    assert c.domain_policy.max_term_chars == 100
    assert c.domain_policy.max_synonyms == 8
    assert c.domain_policy.max_synonym_chars == 100
    assert c.domain_policy.max_definition_chars == 300
    assert c.domain_policy.max_query_expansions == 4
    assert c.domain_policy.max_query_expansion_chars == 120
    assert c.domain_policy.max_answer_note_chars == 300
    assert c.domain_policy.max_policy_chars == 1000
    assert c.domain_policy.max_policy_tokens == 800
    assert c.domain_policy.max_matched_hints == 8
    assert c.domain_policy.max_hint_tokens == 600
    assert c.domain_policy.max_rewrite_queries == 5

    assert c.llm_retry.max_attempts == 3
    assert c.llm_retry.backoff_base_s == 0.5

    assert c.jobs.visibility_timeout_s == 1800.0
    assert c.jobs.max_attempts == 3
    assert c.jobs.poll_interval_s == 2.0
    assert c.jobs.extract_isolation is True
    assert c.jobs.extract_timeout_s == 300.0
    assert c.jobs.extract_memory_limit_mb == 2048

    assert c.runtime.briefing_lock_timeout_s == 90.0
    assert c.runtime.upload_batch_limit == 5
    assert c.runtime.form_max_bytes == 512 * 1024
    assert c.runtime.suggestions_ttl_hours == 24
    assert c.runtime.briefing_ttl_hours == 24

    assert c.ui.language == "zh-TW"

    assert c.auth.local_login_enabled is True
    assert c.auth.login_rate_limit_enabled is True
    assert c.auth.login_account_attempt_limit == 5
    assert c.auth.login_account_window_seconds == 900
    assert c.auth.login_account_cooldown_seconds == 900
    assert c.auth.login_verification_max_concurrency == 4
    assert c.auth.login_verification_lease_seconds == 30
    assert c.auth.login_verification_busy_retry_after_seconds == 1
    assert c.auth.trusted_header_enabled is False
    assert c.auth.trusted_header_secret == ""
    assert c.auth.trusted_header_secret_header == "X-NotebookLM-Auth-Secret"
    assert c.auth.trusted_header_user_header == "X-Forwarded-User"
    assert c.auth.trusted_header_email_header == "X-Forwarded-Email"
    assert c.auth.trusted_header_name_header == "X-Forwarded-Name"
    assert c.auth.trusted_header_groups_header == "X-Forwarded-Groups"
    assert c.auth.trusted_header_admin_groups == ""
    assert c.auth.trusted_header_auto_provision is True
    assert c.auth.trusted_header_provider == "trusted_header"
    assert c.auth.oidc_enabled is False
    assert c.auth.oidc_provider == "oidc"
    assert c.auth.oidc_issuer == ""
    assert c.auth.oidc_discovery_url == ""
    assert c.auth.oidc_client_id == ""
    assert c.auth.oidc_client_secret == ""
    assert c.auth.oidc_scopes == "openid profile email"
    assert c.auth.oidc_redirect_path == "/auth/oidc/callback"
    assert c.auth.oidc_token_auth_method == "client_secret_basic"
    assert c.auth.oidc_email_claim == "email"
    assert c.auth.oidc_name_claim == "name"
    assert c.auth.oidc_groups_claim == "groups"
    assert c.auth.oidc_admin_groups == ""
    assert c.auth.oidc_auto_provision is True
    assert c.auth.oidc_allowed_algorithms == "RS256"


def test_toml_file_overrides_defaults(tmp_path, monkeypatch):
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        "[retrieval]\nvector_weight = 0.6\nfinal_chunk_count = 8\n"
        "[chunking]\nlatin_target_chars = 1000\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(config_file))
    c = cfg.load_config()

    assert c.retrieval.vector_weight == 0.6        # overridden
    assert c.retrieval.final_chunk_count == 8      # overridden
    assert c.retrieval.keyword_weight == 0.3       # untouched default
    assert c.chunking.latin_target_chars == 1000   # overridden in another group


def test_env_beats_toml_and_coerces_types(tmp_path, monkeypatch):
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        "[retrieval]\nvector_weight = 0.6\n"
        "[auth]\ntrusted_header_enabled = false\noidc_enabled = false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(config_file))
    monkeypatch.setenv("NOTEBOOKLM_RETRIEVAL_VECTOR_WEIGHT", "0.55")
    monkeypatch.setenv("NOTEBOOKLM_RETRIEVAL_CANDIDATE_POOL_SIZE", "30")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ENABLED", "true")
    c = cfg.load_config()

    assert c.retrieval.vector_weight == 0.55       # env wins over TOML, coerced to float
    assert isinstance(c.retrieval.vector_weight, float)
    assert c.retrieval.candidate_pool_size == 30   # env string coerced to int
    assert isinstance(c.retrieval.candidate_pool_size, int)
    assert c.auth.trusted_header_enabled is True
    assert c.auth.oidc_enabled is True


def test_missing_file_is_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(tmp_path / "nope.toml"))
    c = cfg.load_config()
    assert c.retrieval.vector_weight == 0.7  # falls back to defaults cleanly


def test_example_toml_matches_code_defaults(tmp_path, monkeypatch):
    """The shipped config.example.toml must equal the dataclass defaults, so the
    template never silently drifts from the real defaults."""
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / "config.example.toml"
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(example))
    from_example = cfg.load_config()
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(tmp_path / "absent.toml"))
    defaults = cfg.load_config()
    assert from_example == defaults


def test_deprecated_max_source_bytes_key_is_still_honoured(tmp_path, monkeypatch):
    """A deployment that set the pre-rename key keeps working.

    `max_source_bytes` shipped in 0.3.0 and was renamed to
    `extract_max_file_bytes` because it read as a near-synonym of
    `upload_max_file_bytes` while meaning a different pipeline stage. Renaming a
    released config key must not silently reset it to the default.
    """
    toml = tmp_path / "legacy.toml"
    toml.write_text("[runtime]\nmax_source_bytes = 1234567\n", encoding="utf-8")
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(toml))
    assert cfg.load_config().runtime.extract_max_file_bytes == 1234567

    monkeypatch.setenv("NOTEBOOKLM_RUNTIME_MAX_SOURCE_BYTES", "7654321")
    assert cfg.load_config().runtime.extract_max_file_bytes == 7654321


def test_new_key_wins_over_the_deprecated_one(tmp_path, monkeypatch):
    """The alias is a fallback, not an override — the current name takes priority."""
    toml = tmp_path / "both.toml"
    toml.write_text(
        "[runtime]\nmax_source_bytes = 1111111\nextract_max_file_bytes = 2222222\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(toml))
    assert cfg.load_config().runtime.extract_max_file_bytes == 2222222


def test_feedback_group_reads_toml_and_env(tmp_path, monkeypatch):
    toml = tmp_path / "config.toml"
    toml.write_text(
        "[feedback]\nenabled = false\nother_reason_max_chars = 50\n", encoding="utf-8"
    )
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(toml))
    monkeypatch.setenv("NOTEBOOKLM_FEEDBACK_ADMIN_PAGE_LIMIT", "7")
    c = cfg.load_config()

    assert c.feedback.enabled is False              # from TOML
    assert c.feedback.other_reason_max_chars == 50  # from TOML
    assert c.feedback.admin_page_limit == 7         # from env
    assert c.feedback.admin_page_limit_max == 300   # untouched default


def test_every_appconfig_group_is_loaded_from_toml(tmp_path, monkeypatch):
    """A group added to `AppConfig` but not to `load_config()` keeps its
    defaults forever, silently (that is how `[feedback]` shipped). Override
    one field of every group via TOML and check each one took effect."""
    import dataclasses

    lines = []
    expected = {}
    for group in dataclasses.fields(cfg.AppConfig):
        group_cls = group.default_factory
        field = next(
            f for f in dataclasses.fields(group_cls) if f.type in (bool, int, float, str)
        )
        default = getattr(group_cls(), field.name)
        if field.type is bool:
            value, literal = (not default), str(not default).lower()
        elif field.type is str:
            value = f"{default}-override"
            literal = f'"{value}"'
        else:
            value = default + 1
            literal = str(value)
        lines.append(f"[{group.name}]\n{field.name} = {literal}\n")
        expected[(group.name, field.name)] = value
    toml = tmp_path / "config.toml"
    toml.write_text("".join(lines), encoding="utf-8")
    monkeypatch.setenv("NOTEBOOKLM_CONFIG_FILE", str(toml))
    c = cfg.load_config()

    not_loaded = [
        group for (group, name), value in expected.items()
        if getattr(getattr(c, group), name) != value
    ]
    assert not_loaded == []
