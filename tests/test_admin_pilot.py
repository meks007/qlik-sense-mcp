"""Admin pilot tests: production Qlik and MariaDB are not required."""

import hashlib
import importlib.util
import json
import time
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from qlik_sense_mcp_server import admin_store

A = '00000000-0000-0000-0000-000000000001'
B = '00000000-0000-0000-0000-000000000002'


def entry(app_id, summary='Line quality', aliases='coating scrap'):
    return dict(app_id=app_id, summary=summary, aliases=aliases, example_questions='',
                exclusions='', preferred_source='')


class TestCatalog(unittest.TestCase):
    def test_alias_search_and_visibility(self):
        repo = Mock(spec=['get_app_by_id'])
        repo.get_app_by_id.side_effect = [{'error': 'HTTP 403: denied'},
                                        {'id': B, 'published': True, 'name': 'Published Qlik app',
                                         'description': 'Qlik description'}]
        result = admin_store.recommend('Find coating scrap', [entry(A, 'Restricted'), entry(B)], repo)
        self.assertEqual(result['status'], 'matches')
        self.assertEqual([x['app_id'] for x in result['apps']], [B])
        self.assertNotIn('Restricted', json.dumps(result))
        self.assertEqual(result['apps'][0]['qlik_description'], 'Qlik description')

    def test_catalog_miss_does_not_contact_qlik(self):
        repo = Mock()
        self.assertEqual(admin_store.recommend('invoices', [entry(A)], repo),
                         {'status': 'no_match', 'apps': []})
        repo.get_app_by_id.assert_not_called()

    def test_upstream_failure_is_not_no_match(self):
        repo = Mock()
        repo.get_app_by_id.return_value = {'error': 'HTTP 503: offline'}
        self.assertEqual(admin_store.recommend('scrap', [entry(A)], repo),
                         {'status': 'visibility_unavailable', 'apps': []})

    def test_unpublished_qlik_app_is_not_returned(self):
        repo = Mock()
        repo.get_app_by_id.return_value = {'id': A, 'published': False}
        self.assertEqual(admin_store.recommend('scrap', [entry(A)], repo),
                         {'status': 'no_match', 'apps': []})


@unittest.skipUnless(all(importlib.util.find_spec(m) for m in ('starlette', 'jwt', 'cryptography')),
                     'requires installed admin runtime')
class TestIssue(unittest.TestCase):
    def test_admin_identity_is_signed_and_only_fingerprint_is_persisted(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        from qlik_sense_mcp_server import web_admin

        cursor = Mock()

        @contextmanager
        def fake_db():
            yield cursor

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        selected = datetime.fromtimestamp(time.time() + 3600, timezone.utc).strftime('%Y-%m-%dT%H:%M')
        with patch.object(admin_store, 'db', fake_db):
            token = web_admin.issue_token(key, ('userId', 'userDirectory'), {},
                                         'new-analyst', 'COMPANY', selected, 1, 'admin')
        claims = jwt.decode(token, key.public_key(), algorithms=['RS256'])
        self.assertEqual(claims['userId'], 'new-analyst')
        self.assertEqual(claims['userDirectory'], 'COMPANY')
        writes = cursor.execute.call_args_list
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[0].args[1][0], hashlib.sha256(token.encode()).digest())
        self.assertNotIn(token, repr(writes))

    def test_past_and_excess_expiry_are_rejected(self):
        from qlik_sense_mcp_server.web_admin import expiry_timestamp

        for selected in ('2026-01-01T00:00', '2026-01-04T00:00'):
            with self.assertRaises(ValueError):
                expiry_timestamp(selected, 1767312000, 1)  # 2026-01-02T00:00Z
