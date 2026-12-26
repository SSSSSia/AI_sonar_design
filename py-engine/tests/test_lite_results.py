"""Offline checks for both deployment modes. Isolate Celery's default app and SQL metadata."""

import os
from pathlib import Path
import subprocess
import sys
from textwrap import dedent


def _check(source, *, lite=True):
    env = {
        **os.environ,
        "SONAR_LITE": "1" if lite else "0",
        "CELERY_RESULT_BACKEND": "redis://unused.invalid:6379/0",
        "CELERY_BROKER_URL": "amqp://unused.invalid:5672//",
        "DATABASE_URL": "postgresql+psycopg://unit:unit-password@unused.invalid:5432/tests",
        "REDIS_URL": "redis://unused.invalid:6379/1",
    }
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-c", dedent(source)],
        cwd=Path(__file__).resolve().parents[1], env=env, text=True, encoding="utf-8",
        capture_output=True, timeout=40,
    )
    assert result.returncode == 0, result.stderr


def test_lite_overrides_old_redis_and_bypasses_cache_without_network():
    _check("""
        from unittest.mock import patch
        import app_config
        from worker.celery_app import celery_app, PostgresResults, ResultModelBase
        from storage import cache
        from sqlalchemy import create_mock_engine

        with patch('redis.Redis.from_url') as redis, patch('psycopg.connect') as postgres:
            backend = celery_app.backend
            assert isinstance(backend, PostgresResults)
            assert celery_app.conf.result_backend == 'db+' + app_config.DATABASE_URL
            assert celery_app.conf.broker_url.startswith('amqp://')
            assert backend.url == app_config.DATABASE_URL
            assert backend.expires.total_seconds() == 3600
            assert 'unit-password' not in backend.as_uri()
            assert app_config._postgres_result_backend('postgresql://host/db') == 'db+postgresql+psycopg://host/db'
            assert cache.get_str('llm','key') is None
            assert not cache.set_str('key','value',60)
            assert cache.invalidate_kb() == cache.invalidate_llm() == 0
            stats = cache.stats()
            assert not stats['redis_available'] and not stats['redis_enabled']
            assert stats['layers']['llm']['miss'] == 0
            redis.assert_not_called()
            postgres.assert_not_called()

        ddl = []
        def record(stmt, *_, **__):
            ddl.append(str(stmt.compile(dialect=engine.dialect)))
        engine = create_mock_engine(backend.url, record)
        ResultModelBase.metadata.create_all(engine, checkfirst=False)
        for name in ('celery_taskmeta','celery_tasksetmeta','task_id_sequence','taskset_id_sequence'):
            assert 'sonarcad_results.' + name in ' '.join(ddl)
    """)


def test_concurrent_initialization_locks_before_ddl_and_retries_after_rollback():
    _check("""
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import MagicMock, patch
        from worker.celery_app import _ResultSessions, ResultModelBase

        manager = _ResultSessions()
        engine = MagicMock()
        events = []
        conn = engine.begin.return_value.__enter__.return_value
        conn.execute.side_effect = lambda query: events.append(str(query))
        with patch.object(ResultModelBase.metadata,'create_all',side_effect=RuntimeError):
            try:
                manager.prepare_models(engine)
            except RuntimeError:
                pass
            assert not manager.prepared
        with patch.object(ResultModelBase.metadata,'create_all') as create:
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(manager.prepare_models, [engine] * 8))
            create.assert_called_once_with(conn,checkfirst=True)
        assert events == ['SELECT pg_advisory_xact_lock(27391, 1)',
                          'CREATE SCHEMA IF NOT EXISTS sonarcad_results'] * 2
        assert manager.prepared
    """)


def test_idle_worker_cleanup_removes_old_results_without_beat():
    _check("""
        from datetime import datetime, timedelta, timezone
        from unittest.mock import Mock, patch
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from celery import states
        from worker.celery_app import (celery_app, ResultModelBase, schedule_result_cleanup,
                                      _cleanup_results)

        backend = celery_app.backend
        # Same Celery result model, in-memory SQLite transport with PostgreSQL schema omitted.
        engine = create_engine('sqlite:///:memory:', execution_options={
            'schema_translate_map': {'sonarcad_results':None}})
        ResultModelBase.metadata.create_all(engine)
        sender = Mock(app=celery_app)
        with patch.object(backend, 'ResultSession', sessionmaker(bind=engine)):
            backend.store_result('done', {'payload':'ok'}, states.SUCCESS)
            backend.store_result('old', {'payload':'expired'}, states.SUCCESS)
            with backend.ResultSession() as session:
                session.query(backend.task_cls).filter_by(task_id='old').update(
                    {'date_done':datetime.now(timezone.utc)-timedelta(hours=2)})
                session.commit()
            schedule_result_cleanup(sender)
            sender.timer.call_repeatedly.assert_called_once_with(300, _cleanup_results)
            assert celery_app.AsyncResult('done').result == {'payload':'ok'}
            assert celery_app.AsyncResult('old').state == states.PENDING
    """)


def test_standard_mode_retains_separate_redis_urls_and_native_expiration():
    _check("""
        from unittest.mock import Mock
        from storage import cache
        from worker.celery_app import celery_app, schedule_result_cleanup

        assert celery_app.conf.result_backend == 'redis://unused.invalid:6379/0'
        assert cache.REDIS_URL == 'redis://unused.invalid:6379/1'
        sender = Mock(app=celery_app)
        schedule_result_cleanup(sender)
        sender.timer.call_repeatedly.assert_not_called()
    """, lite=False)
