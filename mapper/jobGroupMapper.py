import sqlite3

from common import sqlBase
from common.LNG import G


def initSchema(cursor):
    cursor.execute(
        'create table if not exists job_group ('
        'id integer primary key autoincrement, '
        'name text not null unique, '
        'sortOrder integer not null default 0, '
        "createTime integer default (strftime('%s', 'now')))"
    )
    if cursor.execute("select 1 from sqlite_master where type='table' and name='job'").fetchone():
        jobColumns = {row[1] for row in cursor.execute('pragma table_info(job)')}
        if 'groupId' not in jobColumns:
            cursor.execute('alter table job add column groupId integer default null')
        cursor.execute('create index if not exists idx_job_group on job(groupId)')
        cursor.execute(
            'create trigger if not exists clean_job_group after delete on job_group begin '
            'update job set groupId=null where groupId=old.id; end'
        )
        cursor.execute(
            'update job set groupId=null where groupId is not null and '
            'not exists (select 1 from job_group where job_group.id=job.groupId)'
        )


def overview(includeJobs=False):
    with sqlBase.DB_LOCK:
        groups = sqlBase.fetchall_to_table(
            'select g.id, g.name, g.sortOrder, g.createTime, count(j.id) as jobCount '
            'from job_group g left join job j on j.groupId = g.id '
            'group by g.id order by g.sortOrder asc, g.id asc'
        )
        totalCount = sqlBase.fetch_first_val('select count(id) from job')
        ungroupedCount = sqlBase.fetch_first_val('select count(id) from job where groupId is null')
        result = {
            'groups': groups,
            'totalCount': totalCount,
            'ungroupedCount': ungroupedCount,
        }
        if includeJobs:
            result['jobs'] = sqlBase.fetchall_to_table(
                'select id, remark, srcPath, dstPath, enable, groupId from job order by createTime desc, id desc'
            )
        return result


def getGroupNamesByIds(groupIds):
    ids = [int(groupId) for groupId in groupIds if groupId is not None]
    if not ids:
        return {}
    placeholders = ','.join('?' for _ in ids)
    rows = sqlBase.fetchall_to_table(
        f'select id, name from job_group where id in ({placeholders})',
        tuple(ids),
    )
    return {row['id']: row['name'] for row in rows}


def getGroupById(groupId):
    rows = sqlBase.fetchall_to_table(
        'select g.id, g.name, g.sortOrder, g.createTime, count(j.id) as jobCount '
        'from job_group g left join job j on j.groupId = g.id '
        'where g.id=? group by g.id',
        (int(groupId),),
    )
    if not rows:
        raise ValueError(G('job_group_not_found'))
    return rows[0]


@sqlBase.connect_sql
def create(conn, name):
    try:
        conn.execute('begin immediate')
        nextOrder = conn.execute('select coalesce(max(sortOrder), 0) + 1 from job_group').fetchone()[0]
        groupId = conn.execute(
            'insert into job_group (name, sortOrder) values (?, ?)',
            (name, nextOrder),
        ).lastrowid
        row = conn.execute(
            'select id, name, sortOrder, createTime from job_group where id=?',
            (groupId,),
        ).fetchone()
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        raise ValueError(G('job_group_name_exists'))
    except Exception:
        conn.rollback()
        raise
    return {
        'id': row[0],
        'name': row[1],
        'sortOrder': row[2],
        'createTime': row[3],
        'jobCount': 0,
    }


@sqlBase.connect_sql
def rename(conn, groupId, name):
    groupId = int(groupId)
    try:
        conn.execute('begin immediate')
        cursor = conn.execute('update job_group set name=? where id=?', (name, groupId))
        if cursor.rowcount != 1:
            raise ValueError(G('job_group_not_found'))
        row = conn.execute(
            'select g.id, g.name, g.sortOrder, g.createTime, count(j.id) as jobCount '
            'from job_group g left join job j on j.groupId = g.id '
            'where g.id=? group by g.id',
            (groupId,),
        ).fetchone()
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        raise ValueError(G('job_group_name_exists'))
    except Exception:
        conn.rollback()
        raise
    return {
        'id': row[0],
        'name': row[1],
        'sortOrder': row[2],
        'createTime': row[3],
        'jobCount': row[4],
    }


@sqlBase.connect_sql
def remove(conn, groupId):
    groupId = int(groupId)
    try:
        conn.execute('begin immediate')
        if conn.execute('select 1 from job_group where id=?', (groupId,)).fetchone() is None:
            raise ValueError(G('job_group_not_found'))
        affected = [row[0] for row in conn.execute('select id from job where groupId=?', (groupId,))]
        conn.execute('update job set groupId=null where groupId=?', (groupId,))
        conn.execute('delete from job_group where id=?', (groupId,))
        conn.commit()
        return affected
    except Exception:
        conn.rollback()
        raise


@sqlBase.connect_sql
def assignJobs(conn, jobIds, groupId):
    ids = list(dict.fromkeys(int(jobId) for jobId in jobIds))
    targetGroupId = None if groupId is None else int(groupId)
    try:
        conn.execute('begin immediate')
        if targetGroupId is not None and conn.execute(
            'select 1 from job_group where id=?', (targetGroupId,)
        ).fetchone() is None:
            raise ValueError(G('job_group_not_found'))
        if ids:
            placeholders = ','.join('?' for _ in ids)
            existing = {
                row[0] for row in conn.execute(f'select id from job where id in ({placeholders})', tuple(ids))
            }
            if len(existing) != len(ids):
                raise ValueError(G('job_group_job_missing'))
            conn.execute(
                f'update job set groupId=? where id in ({placeholders})',
                (targetGroupId, *ids),
            )
        conn.commit()
        return ids
    except Exception:
        conn.rollback()
        raise


@sqlBase.connect_sql
def setGroupJobs(conn, groupId, jobIds):
    targetGroupId = int(groupId)
    ids = list(dict.fromkeys(int(jobId) for jobId in jobIds))
    try:
        conn.execute('begin immediate')
        if conn.execute('select 1 from job_group where id=?', (targetGroupId,)).fetchone() is None:
            raise ValueError(G('job_group_not_found'))
        if ids:
            placeholders = ','.join('?' for _ in ids)
            existingJobs = {
                row[0] for row in conn.execute(f'select id from job where id in ({placeholders})', tuple(ids))
            }
            if len(existingJobs) != len(ids):
                raise ValueError(G('job_group_job_missing'))
        currentMembers = {
            row[0] for row in conn.execute('select id from job where groupId=?', (targetGroupId,))
        }
        desiredMembers = set(ids)
        toRemove = sorted(currentMembers - desiredMembers)
        toAdd = sorted(desiredMembers - currentMembers)
        if toRemove:
            placeholders = ','.join('?' for _ in toRemove)
            conn.execute(
                f'update job set groupId=null where groupId=? and id in ({placeholders})',
                (targetGroupId, *toRemove),
            )
        if toAdd:
            placeholders = ','.join('?' for _ in toAdd)
            conn.execute(
                f'update job set groupId=? where id in ({placeholders})',
                (targetGroupId, *toAdd),
            )
        conn.commit()
        return {'added': toAdd, 'removed': toRemove}
    except Exception:
        conn.rollback()
        raise
