"""Scope, immutable evidence, and no automatic lab projection regression checks."""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from services.health_service.care.lab_review import LabReviewRequest, drafts, reviewed_values
from services.health_service.care.document_scope import DocumentScope
from services.health_service.db.models import Report
from services.health_service.db.repositories.report_repository import ReportRepository
from services.health_service.db.repositories.timeline_repository import TimelineRepository
from services.health_service.routers import reports

SHA = 'a'*64


def report(**kw):
    defaults = dict(id=uuid.uuid4(), owner_id=uuid.uuid4(), patient_id=uuid.uuid4(), document_kind='report',
                    storage_path='opaque', content_sha256=SHA, parsed_status='complete', lab_drafts=drafts([{'test_name':'Hb','value_numeric':13.5}]), lab_review=None, lab_reviewed_at=None)
    return SimpleNamespace(**(defaults | kw))


def body(row, **kw):
    return LabReviewRequest.model_validate(dict(original_compared=True, source_sha256=SHA,
        decisions=[dict(candidate_id=row.lab_drafts[0]['id'],action='approve',corrected=dict(test_name='Haemoglobin',value_numeric='14.2',unit='g/dL',date_of_test='2024-01-10'))]) | kw)


def test_untrusted_drafts_and_exact_reviewed_tuple():
    row = report()
    candidate = row.lab_drafts[0]
    assert candidate['value_numeric'] == 13.5
    values = reviewed_values(body(row), row.lab_drafts)
    assert str(values[0]['value_numeric']) == '14.2'
    assert 'explanation_en' not in values[0]
    assert candidate['value_numeric'] == 13.5


@pytest.mark.parametrize('correction', [dict(test_name='Hb',value_numeric='NaN',unit='g/dL'),dict(test_name='Hb',value_numeric='12.12345',unit='g/dL'),dict(test_name='Hb',value_numeric='12'),dict(test_name='Hb',value_numeric='12',value_text='x',unit='g/dL'),dict(test_name=' ',value_text='x'),dict(test_name='Hb',value_text='x',reference_range_low='15',reference_range_high='12')])
def test_invalid_review_tuple_rejected(correction):
    row = report()
    with pytest.raises(ValidationError):
        body(row, decisions=[dict(candidate_id=row.lab_drafts[0]['id'],action='approve',corrected=correction)])


def test_all_candidate_decisions_required_and_explicit():
    row = report()
    valid = body(row)
    with pytest.raises(ValueError):
        reviewed_values(valid, row.lab_drafts + drafts([{'test_name':'WBC'}]))
    with pytest.raises(ValidationError):
        body(row, original_compared=1)
    reject = body(row,decisions=[dict(candidate_id=row.lab_drafts[0]['id'],action='reject')])
    assert reviewed_values(reject,row.lab_drafts) == []


def test_legacy_draft_visibility_and_reader_query_gate():
    row = report(lab_drafts=None)
    old = SimpleNamespace(id=uuid.uuid4(),test_name='WBC',value_numeric=7.2)
    data,state = reports._review_detail(row,[old])
    assert state == 'pending_review' and data[0]['id'] == str(old.id)
    row.content_sha256 = None
    assert reports._review_detail(row,[old])[1] == 'review_unavailable'
    for predicate in [ReportRepository(None).clinical_predicate(row.owner_id), TimelineRepository(None).predicate(row.owner_id)]:
        sql=str(predicate.compile(dialect=postgresql.dialect()))
        assert 'reports.lab_reviewed_at IS NOT NULL' in sql and 'reports.lab_review IS NOT NULL' in sql


@pytest.mark.asyncio
async def test_authorized_review_and_duplicate_and_scope_rejected(monkeypatch):
    row=report()
    scope=DocumentScope(row.patient_id,row.owner_id)
    db=MagicMock()
    db.scalar=AsyncMock(return_value=row)
    db.scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: []))
    db.execute=AsyncMock()
    db.flush=AsyncMock()
    monkeypatch.setattr(reports,"authorize",AsyncMock())
    monkeypatch.setattr(reports,"audit",MagicMock())
    get=AsyncMock(return_value=[])
    save=AsyncMock()
    timeline=AsyncMock()
    monkeypatch.setattr(ReportRepository,'get_values_for_report',get)
    monkeypatch.setattr(ReportRepository,'save_report_values',save)
    monkeypatch.setattr(TimelineRepository,'bulk_create_events',timeline)
    wrong=body(row,source_sha256='b'*64)
    with pytest.raises(HTTPException) as error:
        await reports.confirm_lab_review(row.id,wrong,row.owner_id,db,scope)
    assert error.value.status_code == 409 and not db.execute.called
    valid=body(row)
    result=await reports.confirm_lab_review(row.id,valid,row.owner_id,db,scope)
    assert result=={'lab_review_state':'reviewed','approved_count':1,'rejected_count':0}
    assert row.lab_review['source_sha256']==SHA and row.lab_drafts[0]['value_numeric']==13.5
    assert save.await_count==timeline.await_count==1
    assert len(db.execute.await_args_list)==2
    with pytest.raises(HTTPException) as error:
        await reports.confirm_lab_review(row.id,valid,row.owner_id,db,scope)
    assert error.value.status_code == 409 and save.await_count == 1
    db.scalar.return_value=None
    with pytest.raises(HTTPException) as error:
        await reports.confirm_lab_review(row.id,valid,row.owner_id,db,scope)
    assert error.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize('stale',[False,True])
async def test_worker_only_stores_draft_on_current_lease(stale):
    token=uuid.uuid4()
    row=report(parsed_status='processing',processing_token=uuid.uuid4() if stale else token)
    session=MagicMock()
    session.scalar=AsyncMock(return_value=row)
    session.commit=AsyncMock()
    session.__aenter__=AsyncMock(return_value=session)
    session.__aexit__=AsyncMock(return_value=None)
    client=MagicMock()
    client.__aenter__=AsyncMock(return_value=client)
    client.__aexit__=AsyncMock(return_value=None)
    response=MagicMock()
    response.json.return_value={'report_id':str(row.id),'values':[{'test_name':'WBC','value_numeric':7.2}], 'report_date':'2024-01-01'}
    client.post=AsyncMock(return_value=response)
    engine=MagicMock(dispose=AsyncMock())
    with patch('httpx.AsyncClient',return_value=client), patch('sqlalchemy.ext.asyncio.create_async_engine',return_value=engine), patch('sqlalchemy.ext.asyncio.async_sessionmaker',return_value=lambda:session):
        await reports._trigger_parse(str(row.id),str(row.owner_id),'opaque','application/pdf','en-IN','http://never-used','postgresql+asyncpg://never-used',processing_token=str(token),expected_sha256=SHA)
    if stale:
        assert row.parsed_status=='processing' and not session.commit.called
    else:
        assert row.parsed_status=='complete' and row.lab_drafts[0]['test_name']=='WBC'
        assert row.lab_drafts[0]['date_of_test'] is None
        assert session.commit.await_count==1
    assert not session.add.called and not session.add_all.called


def test_migration_sql_is_additive_and_downgrade_is_guarded():
    import importlib.util
    import io
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    migration = Path(__file__).resolve().parents[3]/'infra/migrations/versions/018_lab_review_gate.py'
    spec=importlib.util.spec_from_file_location('lab_gate_migration',migration)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output=io.StringIO()
    context=MigrationContext.configure(dialect_name='postgresql',opts={'as_sql':True,'output_buffer':output})
    with Operations.context(context):
        module.upgrade()
    upgrade=output.getvalue()
    assert 'ADD COLUMN lab_drafts JSON' in upgrade and 'ADD COLUMN lab_review JSON' in upgrade
    assert 'ADD COLUMN lab_reviewed_at TIMESTAMP WITH TIME ZONE' in upgrade
    assert 'DELETE' not in upgrade and 'UPDATE' not in upgrade
    output.seek(0);output.truncate()
    with Operations.context(context):
        module.downgrade()
    downgrade=output.getvalue()
    assert downgrade.index('RAISE EXCEPTION') < downgrade.index('DROP COLUMN')
    assert 'SELECT 1 FROM report_values' in downgrade and 'SELECT 1 FROM timeline_events' in downgrade


def test_http_review_request_response_and_replay(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    row=report()
    scope=DocumentScope(row.patient_id,row.owner_id)
    db=MagicMock()
    db.scalar=AsyncMock(return_value=row)
    db.scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: []))
    db.execute=AsyncMock()
    db.flush=AsyncMock()
    monkeypatch.setattr(reports,'authorize',AsyncMock())
    monkeypatch.setattr(reports,'audit',MagicMock())
    monkeypatch.setattr(ReportRepository,'get_values_for_report',AsyncMock(return_value=[]))
    save=AsyncMock()
    monkeypatch.setattr(ReportRepository,'save_report_values',save)
    monkeypatch.setattr(TimelineRepository,'bulk_create_events',AsyncMock())
    app=FastAPI()
    app.include_router(reports.router)
    app.dependency_overrides[reports.get_db]=lambda:db
    app.dependency_overrides[reports.document_scope]=lambda:scope
    payload=body(row).model_dump(mode='json')
    path=f'/reports/{row.id}/lab-review'
    with TestClient(app) as client:
        assert client.post(path,json=payload).status_code==401
        headers={'x-user-id':str(row.owner_id)}
        assert client.post(path,json=payload | {'original_compared':False},headers=headers).status_code==422
        assert client.post(path,json=payload | {'source_sha256':'b'*64},headers=headers).status_code==409
        accepted=client.post(path,json=payload,headers=headers)
        assert accepted.status_code==200 and accepted.json()['approved_count']==1
        assert client.post(path,json=payload,headers=headers).status_code==409
    assert save.await_count==1


@pytest.mark.asyncio
async def test_patient_qa_query_requires_review():
    from services.health_service.routers.qa import _load_user_report_values
    row=report()
    db=MagicMock()
    db.execute=AsyncMock(return_value=SimpleNamespace(all=lambda:[]))
    assert await _load_user_report_values(db,row.owner_id,scope=DocumentScope(row.patient_id,row.owner_id))==[]
    sql=str(db.execute.await_args.args[0].compile(dialect=postgresql.dialect()))
    assert 'reports.lab_reviewed_at IS NOT NULL' in sql and 'reports.lab_review IS NOT NULL' in sql


@pytest.mark.parametrize('bad_date',[0,0.0,86400,'86400','2024-01-01T00:00:00','2024-1-1','2024-02-30','２０２４-０１-０１'])
def test_explicit_date_rejects_epoch_datetime_or_invalid_dates(bad_date):
    row=report()
    with pytest.raises(ValidationError):
        body(row, decisions=[dict(candidate_id=row.lab_drafts[0]['id'],action='approve',corrected=dict(test_name='Hb',value_numeric='14',unit='g/dL',date_of_test=bad_date))])


@pytest.mark.parametrize('bad_kind',['oversize','wrong_type','duplicate','damaged_row','bad_uuid','bad_value'])
def test_bad_stored_draft_unavailable_without_mutation(bad_kind):
    row=report()
    single=row.lab_drafts[0]
    invalid={'oversize':drafts([{'test_name':'Hb'} for _ in range(250)])+[single], 'wrong_type':{}, 'duplicate':[single,single], 'damaged_row':[{}], 'bad_uuid':[single | {'id':'not-id'}], 'bad_value':[single | {'value_numeric':'14'}]}[bad_kind]
    row.lab_drafts=invalid
    assert reports._review_detail(row,[])==([], 'review_unavailable')
    assert row.lab_drafts is invalid


def test_legacy_oversize_and_bad_marker_fail_closed():
    row=report(lab_drafts=None)
    old=[SimpleNamespace(id=uuid.uuid4(),test_name='Hb') for _ in range(251)]
    assert reports._review_detail(row,old)==([], 'review_unavailable')
    row=report()
    row.lab_reviewed_at=datetime.now(UTC)
    row.lab_review={'source_sha256':SHA,'patient_id':str(row.patient_id),'reviewer_id':str(row.owner_id),'decisions':body(row).model_dump(mode='json')}
    assert reports._review_detail(row,[])[1]=='reviewed'
    row.parsed_status='failed'
    assert reports._review_detail(row,[])==([], 'review_unavailable')
    row.parsed_status='complete';row.lab_review['source_sha256']='b'*64
    assert reports._review_detail(row,[])==([], 'review_unavailable')
    row.lab_review=None
    assert reports._review_detail(row,[])==([], 'review_unavailable')
    row.storage_path='demo://cbc/fictional'
    assert reports._review_detail(row,[])==([], 'not_applicable')


def test_demo_seed_is_gone_without_db_access():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app=FastAPI();app.include_router(reports.router)
    def no_db():
        pytest.fail('obsolete demo route attempted database access')
    app.dependency_overrides[reports.get_db]=no_db
    with TestClient(app) as client:
        assert client.post('/reports/demo/seed').status_code==401
        response=client.post('/reports/demo/seed',headers={'x-user-id':str(uuid.uuid4())})
        assert response.status_code==410
        assert 'values' not in response.json()


@pytest.mark.asyncio
async def test_every_clinical_reader_filters_corrupt_same_length_receipts(monkeypatch):
    from copy import deepcopy
    from datetime import date
    from services.health_service.care import lab_review
    from services.health_service.routers.qa import _load_user_report_values
    good=report()
    good.lab_reviewed_at=datetime.now(UTC)
    good.lab_review={'source_sha256':SHA,'patient_id':str(good.patient_id),'reviewer_id':str(good.owner_id),'decisions':body(good).model_dump(mode='json')}
    cases=[]
    for kind in ('duplicate','wrong_id','wrong_action','wrong_date','wrong_digest','legacy','demo','wrong_scope'):
        bad=deepcopy(good);bad.id=uuid.uuid4()
        if kind=='duplicate':
            bad.lab_drafts.append(deepcopy(bad.lab_drafts[0]))
            bad.lab_review['decisions']['decisions'].append(deepcopy(bad.lab_review['decisions']['decisions'][0]))
        elif kind=='wrong_id':
            bad.lab_review['decisions']['decisions'][0]['candidate_id']=str(uuid.uuid4())
        elif kind=='wrong_action':
            bad.lab_review['decisions']['decisions'][0]['action']='unknown'
        elif kind=='wrong_date':
            bad.lab_review['decisions']['decisions'][0]['corrected']['date_of_test']=86400
        elif kind=='wrong_digest':
            bad.lab_review['decisions']['source_sha256']='b'*64
        elif kind=='legacy':
            bad.lab_review=None;bad.lab_reviewed_at=None;bad.lab_drafts=None
        elif kind=='demo':
            bad.storage_path='demo://test'
        else:
            bad.lab_review['patient_id']=str(uuid.uuid4())
        assert reports._review_detail(bad,[])[1]!='reviewed'
        cases.append(bad)
    def projection(source):
        return SimpleNamespace(id=uuid.uuid4(),owner_id=source.owner_id,report_id=source.id,source_report_id=source.id,
            test_name='Haemoglobin',value_numeric=14.2,value_text=None,unit='g/dL',panel=None,date_of_test=date(2024,1,10),explanation_en=None,source_provenance='Human compared selected measurement with original document')
    valid_projection=projection(good)
    joined=[(projection(source),source) for source in cases]+[(valid_projection,good),(valid_projection,good)]
    # Mismatched joined identity and owners cannot pass even with valid receipt.
    forged=projection(good);forged.owner_id=uuid.uuid4()
    joined += [(forged,good)]
    db=MagicMock()
    db.execute=AsyncMock(return_value=SimpleNamespace(all=lambda:joined))
    scope=DocumentScope(good.patient_id,good.owner_id)
    original=lab_review.receipt_approved_values
    counter={}
    def counted(r):
        counter[r.id]=counter.get(r.id,0)+1
        return original(r)
    monkeypatch.setattr(lab_review,'receipt_approved_values',counted)
    qa=await _load_user_report_values(db,good.owner_id,scope=scope)
    assert len(qa)==1 and counter[good.id]==1
    assert db.execute.await_count==1
    counter.clear()
    repo=TimelineRepository(db,scope)
    timeline=await repo.list_events_for_test(good.owner_id,'Hb')
    assert timeline==[valid_projection] and counter[good.id]==1
    counter.clear()
    summary=await repo.get_timeline_summary(good.owner_id)
    assert len(summary)==1 and summary[0]['data_point_count']==1 and summary[0]['bounded_sample']
    assert summary[0]['sample_limit']==1000 and summary[0]['sample_may_be_truncated']
    assert counter[good.id]==1 and db.execute.await_count==3
    for call, expected_limit in zip(db.execute.await_args_list, [50, 200, 1000], strict=True):
        stmt=call.args[0]
        assert stmt._limit_clause.value == expected_limit
        sql=str(stmt.compile(dialect=postgresql.dialect()))
        assert 'JOIN reports ON' in sql and 'reports.lab_reviewed_at IS NOT NULL' in sql


def test_projection_gate_excludes_all_reject_forged_rows_duplicates_and_old_explanations():
    from copy import deepcopy
    from datetime import date
    from services.health_service.care.lab_review import validated_clinical_rows
    source=report()
    source.lab_drafts=drafts([{'test_name':'Hb'},{'test_name':'WBC'}])
    approved=body(source,decisions=[
        dict(candidate_id=source.lab_drafts[0]['id'],action='approve',corrected=dict(test_name='Hb',value_numeric='14.2',unit='g/dL',date_of_test='2024-01-10',reference_range_low='12.0')),
        dict(candidate_id=source.lab_drafts[1]['id'],action='reject')])
    source.lab_reviewed_at=datetime.now(UTC)
    source.lab_review={'source_sha256':SHA,'patient_id':str(source.patient_id),'reviewer_id':str(source.owner_id),'decisions':approved.model_dump(mode='json')}
    row=SimpleNamespace(id=uuid.uuid4(),owner_id=source.owner_id,report_id=source.id,source_report_id=source.id,
        test_name='Hb',value_numeric=14.2,unit='g/dL',date_of_test=date(2024,1,10),reference_range_low=12.0,
        source_provenance='Human compared selected measurement with original document')
    invalid=[]
    for field,value in [('test_name','WBC'),('value_numeric',7.2),('unit','mg/dL'),('date_of_test',date(2024,1,11)),
                        ('reference_range_low',11.0),('source_provenance','old OCR'),('concept_id','legacy')]:
        changed=deepcopy(row);changed.id=uuid.uuid4();setattr(changed,field,value);invalid.append((changed,source))
    duplicate=deepcopy(row);duplicate.id=uuid.uuid4()
    old=deepcopy(row);old.id=uuid.uuid4();old.explanation_en='Unreviewed advice'
    for field in ('report_id','source_report_id'):
        joined=invalid+[(row,source),(duplicate,source)]
        if field=='report_id':
            joined=[(old,source)]+joined
        assert list(validated_clinical_rows(joined,field))==[row]
    rejected=LabReviewRequest.model_validate({'original_compared':True,'source_sha256':SHA,
        'decisions':[{'candidate_id':cand['id'],'action':'reject'} for cand in source.lab_drafts]})
    source.lab_review['decisions']=rejected.model_dump(mode='json')
    assert reports._review_detail(source,[])[1]=='reviewed'
    assert list(validated_clinical_rows([(row,source)],'report_id'))==[]
    assert list(validated_clinical_rows([(row,source)],'source_report_id'))==[]


@pytest.mark.asyncio
async def test_report_detail_never_returns_stale_or_rejected_clinical_values(monkeypatch):
    from datetime import date
    from decimal import Decimal
    from services.health_service.db.models import ReportValue
    source=report()
    source.original_filename='fictional.pdf';source.uploaded_at=datetime.now(UTC)
    source.document_date=None;source.original_size_bytes=10;source.stored_size_bytes=100
    source.extracted_text=None;source.processing_note=None
    source.lab_reviewed_at=datetime.now(UTC)
    source.lab_review={'source_sha256':SHA,'patient_id':str(source.patient_id),'reviewer_id':str(source.owner_id),
        'decisions':body(source).model_dump(mode='json')}
    approved=ReportValue(id=uuid.uuid4(),owner_id=source.owner_id,report_id=source.id,test_name='Haemoglobin',
        value_numeric=Decimal('14.2'),unit='g/dL',date_of_test=date(2024,1,10),
        source_provenance='Human compared selected measurement with original document')
    stale=ReportValue(id=uuid.uuid4(),owner_id=source.owner_id,report_id=source.id,test_name='WBC',
        value_numeric=Decimal('7.2'),unit='g/dL',date_of_test=date(2024,1,10),
        source_provenance='Legacy OCR',explanation_en='Old explanation')
    monkeypatch.setattr(ReportRepository,'get_by_id',AsyncMock(return_value=source))
    monkeypatch.setattr(ReportRepository,'get_values_for_report',AsyncMock(return_value=[stale,approved]))
    scope=DocumentScope(source.patient_id,source.owner_id)
    detail=await reports.get_report(source.id,source.owner_id,MagicMock(),scope)
    assert detail.lab_review_state=='reviewed'
    assert [v.test_name for v in detail.values]==['Haemoglobin']
    source.lab_review['decisions']=body(source,decisions=[{'candidate_id':source.lab_drafts[0]['id'],'action':'reject'}]).model_dump(mode='json')
    detail=await reports.get_report(source.id,source.owner_id,MagicMock(),scope)
    assert detail.lab_review_state=='reviewed' and detail.values==[]
