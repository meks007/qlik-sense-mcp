"""Shared, secret-free-at-import storage and routing for the admin pilot."""

import os
import re
import ssl
from contextlib import contextmanager
from uuid import UUID

FIELDS = ('summary', 'aliases', 'example_questions', 'exclusions', 'preferred_source')
CATALOG_CAP = 500
VISIBILITY_CHECK_CAP = 12


def deployment():
    value = os.getenv('QLIK_CATALOG_DEPLOYMENT', 'default')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value):
        raise ValueError('Invalid QLIK_CATALOG_DEPLOYMENT')
    return value


@contextmanager
def db():
    import pymysql

    ca = os.getenv('QLIK_ADMIN_DB_CA')
    socket = os.getenv('QLIK_ADMIN_DB_SOCKET')
    if socket:
        network = {'unix_socket': socket}
    else:
        network = {'host': os.environ['QLIK_ADMIN_DB_HOST'],
                   'port': int(os.getenv('QLIK_ADMIN_DB_PORT', '3306')),
                   'ssl': ssl.create_default_context(cafile=ca)}
    conn = pymysql.connect(
        **network, user=os.environ['QLIK_ADMIN_DB_USER'],
        password=os.environ['QLIK_ADMIN_DB_PASSWORD'],
        database=os.environ['QLIK_ADMIN_DB_NAME'], charset='utf8mb4', binary_prefix=True,
        cursorclass=pymysql.cursors.DictCursor, connect_timeout=3,
        read_timeout=4, write_timeout=4, autocommit=False,
    )
    try:
        with conn.cursor() as cursor:
            yield cursor
        conn.commit()
    finally:
        conn.close()


def app_guid(value):
    return str(UUID(value))


def published_entries():
    with db() as cur:
        cur.execute('SELECT app_id, summary, aliases, example_questions, exclusions, preferred_source '
                    'FROM mcp_published_catalog WHERE deployment=%s ORDER BY app_id LIMIT %s',
                    (deployment(), CATALOG_CAP + 1))
        entries = cur.fetchall()
    if len(entries) > CATALOG_CAP:
        raise ValueError('Catalog exceeds the pilot limit')
    return entries


def words(text):
    return set(re.findall(r'[^\W_]+', text.casefold())) - {
        'the', 'a', 'an', 'for', 'in', 'by', 'on', 'about', 'data', 'find',
        'show', 'me', 'of', 'and', 'mit', 'und', 'für', 'der', 'die', 'das',
        'zu', 'daten', 'nach', 'zeige', 'mir', 'von', 'im', 'ist', 'ein', 'eine',
    }


def recommend(query, entries, repo):
    """No Engine access. Authorize every returned app with the caller's QRS client."""
    terms = words(query)
    hits = []
    for row in entries:
        aliases = words(row['aliases']) & terms
        summary = words(row['summary']) & terms
        examples = words(row['example_questions']) & terms
        preferred = words(row['preferred_source']) & terms
        matched = aliases | summary | examples | preferred
        if not matched:
            continue
        score = 4 * len(aliases) + 2 * len(summary) + 2 * len(examples) + len(preferred)
        hits.append((score, row['app_id'], row, matched))
    hits.sort(key=lambda hit: (-hit[0], hit[1]))
    result = []
    unavailable = False
    for _, aid, row, matched in hits[:VISIBILITY_CHECK_CAP]:
        meta = repo.get_app_by_id(app_guid(aid))
        if not isinstance(meta, dict) or meta.get('error'):
            error = str(meta.get('error', '')) if isinstance(meta, dict) else ''
            if not re.match(r'^HTTP (403|404)\b', error):
                unavailable = True
            continue
        if str(meta.get('id', '')).lower() != aid or meta.get('published') is not True:
            continue
        result.append({'app_id': aid, 'name': meta.get('name', ''),
                       'qlik_description': meta.get('description') or '',
                       'guidance': row['summary'], 'exclusions': row['exclusions'],
                       'preferred_source': row['preferred_source'],
                       'matched_terms': sorted(matched), 'source': 'curated_catalog'})
        if len(result) == 3:
            break
    return {'status': 'matches' if result else ('visibility_unavailable' if unavailable else 'no_match'),
            'apps': result}
