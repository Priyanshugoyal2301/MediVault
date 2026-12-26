import React,{useEffect,useLayoutEffect,useRef,useState} from 'react';
import {documentBlob,request,scoped} from '../api';
import {ErrorNotice,Field,Modal} from '../components/UI';

const fields=[
  ['test_name','Measurement name',200],['panel','Panel',100],
  ['value_numeric','Numeric result',12],['value_text','Text result',200],['unit','Unit',100],
  ['reference_range_low','Reference lower bound',12],['reference_range_high','Reference upper bound',12],
  ['reference_range_text','Reference range as written',200],['date_of_test','Measurement date',10]
];
const numericKeys=['value_numeric','reference_range_low','reference_range_high'];
const textKeys=fields.filter(([key])=>!numericKeys.includes(key)&&key!=='date_of_test');
const exactDecimal=/^[+-]?(?:\d{1,6}(?:\.\d{1,4})?|\.\d{1,4})$/;
const shaPattern=/^[0-9a-f]{64}$/;
const idPattern=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const metadataLimits={date_of_test:10,date_type:50,date_confidence:20,source_provenance:200,source_row:500,review_reason:200};
const hasDigest=report=>typeof report.lab_source_sha256==='string'&&shaPattern.test(report.lab_source_sha256);
const nullableString=(value,max)=>value==null||(typeof value==='string'&&value.length<=max);
const nullableNumber=value=>value==null||(typeof value==='number'&&Number.isFinite(value));
const calendarDate=value=>typeof value==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(value)&&value.slice(0,4)!=='0000'&&!Number.isNaN(Date.parse(value+'T00:00:00Z'))&&new Date(value+'T00:00:00Z').toISOString().slice(0,10)===value;
const optional=value=>value.trim()||null;
function validDate(value){
  if(!/^\d{4}-\d{2}-\d{2}$/.test(value))return false;
  const date=new Date(value+'T00:00:00Z');
  const now=new Date(),today=[now.getFullYear(),String(now.getMonth()+1).padStart(2,'0'),String(now.getDate()).padStart(2,'0')].join('-');
  return !Number.isNaN(date.getTime())&&date.toISOString().slice(0,10)===value&&value<=today&&value.slice(0,4)!=='0000';
}
function initialRows(candidates){
  return candidates.map(candidate=>({candidate,action:'',corrected:Object.fromEntries(
    fields.map(([key])=>[key,String(candidate[key]??'')])
  )}));
}
function correctedTuple(row){
  const tuple=Object.fromEntries(fields.map(([key])=>[key,optional(row.corrected[key])]));
  if(!tuple.test_name||tuple.test_name==='(Unrecognized measurement)')throw new Error('Enter the measurement name as printed.');
  for(const [key,label,max] of textKeys)if(tuple[key]&&tuple[key].length>max)throw new Error(label+' is too long.');
  for(const key of numericKeys)if(tuple[key]!==null&&!exactDecimal.test(tuple[key]))throw new Error('Enter a decimal with up to six whole digits and four decimal places.');
  if((tuple.value_numeric===null)===(tuple.value_text===null))throw new Error('Provide exactly one numeric or text result.');
  if(tuple.value_numeric!==null&&!tuple.unit)throw new Error('Enter the unit as printed for a numeric result.');
  if(tuple.reference_range_low!==null&&tuple.reference_range_high!==null&&Number(tuple.reference_range_low)>Number(tuple.reference_range_high))throw new Error('The reference range is reversed.');
  if(tuple.date_of_test&&!validDate(tuple.date_of_test))throw new Error('Enter a valid, non-future measurement date or leave it blank.');
  return tuple;
}

function validCandidate(row){
  return row&&typeof row==='object'&&!Array.isArray(row)&&typeof row.id==='string'&&idPattern.test(row.id)&&
    typeof row.test_name==='string'&&row.test_name.trim().length>0&&row.test_name.length<=200&&
    textKeys.every(([key,,max])=>nullableString(row[key],max))&&numericKeys.every(key=>nullableNumber(row[key]))&&
    Object.entries(metadataLimits).every(([key,max])=>nullableString(row[key],max));
}
export function validLabCandidates(report){
  const rows=report.lab_candidates;
  return Array.isArray(rows)&&rows.length>0&&rows.length<=250&&rows.every(validCandidate)&&new Set(rows.map(row=>row.id.toLowerCase())).size===rows.length;
}
export function validLabDisplayValues(values,strict=false){
  return Array.isArray(values)&&values.length<=250&&values.every(row=>row&&typeof row==='object'&&!Array.isArray(row)&&
    typeof row.id==='string'&&row.id.length>0&&(!strict||idPattern.test(row.id))&&typeof row.test_name==='string'&&row.test_name.trim().length>0&&row.test_name.length<=200&&
    textKeys.every(([key,,max])=>nullableString(row[key],max))&&numericKeys.every(key=>nullableNumber(row[key]))&&
    (row.date_of_test==null||calendarDate(row.date_of_test))&&nullableString(row.explanation_en,10000)&&nullableString(row.explanation_hi,10000)&&
    (!strict||((row.value_numeric!=null)!==(typeof row.value_text==='string'&&row.value_text.trim().length>0)))&&
    (!strict||row.value_numeric==null||(typeof row.unit==='string'&&row.unit.trim().length>0))&&
    (!strict||numericKeys.every(key=>row[key]==null||exactDecimal.test(String(row[key]))))&&
    (!strict||row.date_of_test==null||validDate(row.date_of_test))&&
    (!strict||row.reference_range_low==null||row.reference_range_high==null||row.reference_range_low<=row.reference_range_high))&&new Set(values.map(row=>row.id.toLowerCase())).size===values.length;
}
async function fileSha256(blob){
  if(!globalThis.crypto?.subtle)throw new Error('Secure original-file verification is unavailable in this browser.');
  const bytes=new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256',await blob.arrayBuffer()));
  return Array.from(bytes,x=>x.toString(16).padStart(2,'0')).join('');
}

export function canReviewLab(report){
  return report.document_kind==='report'&&report.parsed_status==='complete'&&report.lab_review_state==='pending_review'&&hasDigest(report)&&validLabCandidates(report);
}
export function isReviewedLab(report){
  return report.document_kind==='report'&&report.parsed_status==='complete'&&report.lab_review_state==='reviewed'&&hasDigest(report)&&validLabCandidates(report)&&validLabDisplayValues(report.values,true)&&report.values.length<=report.lab_candidates.length;
}

export default function LabReview(props){
  const {report,patient}=props;
  return <Review key={JSON.stringify([patient.id,report.id,report.lab_source_sha256,report.lab_review_state,Array.isArray(report.lab_candidates)?report.lab_candidates.map(row=>row?.id):null,patient.writable_scopes.includes('documents')])} {...props}/>;
}

function Review({report,patient,onClose,onResolved,onSaveState}){
  const allowed=patient.writable_scopes.includes('documents')&&canReviewLab(report);
  const [rows,setRows]=useState(()=>initialRows(allowed?report.lab_candidates:[]));
  const [original,setOriginal]=useState(null),[sourceError,setSourceError]=useState('');
  const [compared,setCompared]=useState(false),[busy,setBusy]=useState(false),[reconcile,setReconcile]=useState(false),[error,setError]=useState('');
  const active=useRef(false),operation=useRef(null),acknowledgedSave=useRef(false);
  const detailPath=scoped(`/reports/${report.id}`,patient.id);
  useLayoutEffect(()=>{active.current=true;return()=>{active.current=false;operation.current?.abort();};},[]);
  useEffect(()=>{
    if(!allowed)return;
    let stopped=false,url;
    (async()=>{
      try{
        const blob=await documentBlob(report.id,patient.id);
        const digest=await fileSha256(blob);
        if(stopped)return;
        if(digest!==report.lab_source_sha256)throw new Error('The original file does not match this extraction. Review is unavailable.');
        url=URL.createObjectURL(blob);
        setOriginal({url,type:blob.type});
      }catch(e){if(!stopped)setSourceError(e);}
    })();
    return()=>{stopped=true;if(url)URL.revokeObjectURL(url);};
  },[allowed,report.id,report.lab_source_sha256,patient.id]);

  function change(id,key,value){
    setRows(previous=>previous.map(row=>row.candidate.id!==id?row:
      key==='action'?{...row,action:value}:{...row,corrected:{...row.corrected,[key]:value}}));
    setCompared(false);
  }
  const approved=rows.filter(row=>row.action==='approve').length;
  const rejected=rows.filter(row=>row.action==='reject').length;
  const complete=approved+rejected===rows.length&&rows.length>0;
  function current(controller){return active.current&&operation.current===controller&&!controller.signal.aborted;}
  async function refresh(controller,notice){
    try{
      const fresh=await request(detailPath,{signal:controller.signal});
      if(!current(controller))return;
      if(fresh?.id!==report.id||!Array.isArray(fresh.values)||!['reviewed','pending_review','review_unavailable','not_applicable'].includes(fresh.lab_review_state)||(fresh.lab_review_state==='reviewed'&&!isReviewedLab(fresh))||(acknowledgedSave.current&&!isReviewedLab(fresh)))throw new Error('Review state could not be confirmed.');
      onResolved(fresh,isReviewedLab(fresh)?'Latest saved review is displayed. The current approved subset comes from the server; this does not establish which submission was saved.':notice);
    }catch(e){
      if(!current(controller))return;
      if([401,404].includes(e.status)){onResolved(null,'Document access is no longer available.');return;}
      setReconcile(true);setError('Save status could not be confirmed. Refresh review status before trying again.');
    }
  }
  async function runRefresh(){
    if(operation.current)return;
    const controller=new AbortController();operation.current=controller;setBusy(true);setError('');
    try{await refresh(controller,'Review state refreshed. Compare the current source again before finalizing.');}
    finally{if(current(controller)){operation.current=null;setBusy(false);}}
  }
  async function submit(event){
    event.preventDefault();
    if(operation.current||!allowed||!original||!compared||!complete||reconcile)return;
    let decisions;
    try{decisions=rows.map(row=>({candidate_id:row.candidate.id,action:row.action,corrected:row.action==='approve'?correctedTuple(row):null}));}
    catch(e){setError(e);return;}
    const controller=new AbortController();operation.current=controller;setBusy(true);setError('');onSaveState?.('uncertain');
    try{
      await request(scoped(`/reports/${report.id}/lab-review`,patient.id),{method:'POST',signal:controller.signal,
        body:{original_compared:true,source_sha256:report.lab_source_sha256,decisions}});
      if(current(controller)){acknowledgedSave.current=true;onSaveState?.('acknowledged');await refresh(controller,'Current review state was refreshed.');}
    }catch(e){
      if(!current(controller))return;
      if([401,404].includes(e.status)){onResolved(null,'Document access is no longer available.');return;}
      if(e.status===422){onSaveState?.(null);setError(e);setCompared(false);}
      else{setCompared(false);setReconcile(true);await refresh(controller,'Review changed or its save was not confirmed. Reopen the current extraction and compare again.');}
    }finally{if(current(controller)){operation.current=null;setBusy(false);}}
  }
  if(!allowed)return <Modal title="Lab review unavailable" onClose={onClose}><p>Review requires current document write access and a verified extraction source.</p></Modal>;
  const locked=busy||reconcile;
  return <Modal wide title="Review extracted lab measurements" onClose={()=>{if(!busy)onClose(reconcile);}}>
    <p>For <strong>{patient.display_name}</strong> · {report.original_filename}</p>
    <div className="notice warning">OCR may omit or misread measurements. Compare each candidate with the original; approve only entries you can verify. This records a reviewed transcription, not a diagnosis or clinical certification. Rejecting a candidate does not mean the clinical result was incorrect.</div>
    <ErrorNotice error={error}/>{reconcile&&<button type="button" className="button" disabled={busy} onClick={runRefresh}>Refresh review status</button>}
    <div className="prescription-review-grid">
      <section className="review-source">
        <h3>Original document</h3><ErrorNotice error={sourceError}/>
        {original?<><a className="button small" href={original.url} download={report.original_filename}>Download matched original</a>
          {['image/jpeg','image/png','image/webp'].includes(original.type)?<img className="original-document" src={original.url} alt="Original medical document to compare"/>:<p>Open the downloaded original to compare each measurement. This format is not previewed here.</p>}</>:!sourceError&&<p role="status">Checking original document…</p>}
        <details><summary>Unreviewed extracted text</summary><pre className="ocr-text">{report.extracted_text||'No text extracted.'}</pre></details>
      </section>
      <form className="review-fields" onSubmit={submit}>
        <p role="status">{approved} selected to approve · {rejected} selected to exclude · {rows.length-approved-rejected} undecided</p>
        {rows.map((row,index)=><fieldset key={row.candidate.id} disabled={locked} className="medicine-review">
          <legend>Candidate {index+1}: {row.candidate.test_name}</legend>
          <p className="muted">Unreviewed extraction: {row.candidate.value_numeric??row.candidate.value_text??'Unclear'} {row.candidate.unit||''} · {row.candidate.date_of_test||'Date unknown'}</p>
          {row.candidate.source_row&&<blockquote className="source-excerpt">{row.candidate.source_row}</blockquote>}
          {row.candidate.review_reason&&<p className="notice warning">{row.candidate.review_reason}</p>}
          <Field label="Decision"><select value={row.action} onChange={e=>change(row.candidate.id,'action',e.target.value)}>
            <option value="">Choose after comparison</option><option value="approve">Approve reviewed transcription</option><option value="reject">Exclude from reviewed results</option>
          </select></Field>
          {row.action==='approve'&&fields.map(([key,label,max])=><Field key={key} label={label}
            type={key==='date_of_test'?'date':'text'} inputMode={numericKeys.includes(key)?'decimal':undefined}
            value={row.corrected[key]} maxLength={max} onChange={e=>change(row.candidate.id,key,e.target.value)}
            help={key==='date_of_test'?'Leave blank if unknown; it will not create a dated timeline entry.':undefined}/>)}
        </fieldset>)}
        <p className="form-help">Only approved rows will be available as reviewed data. Other measurements may be missing from this extraction. Finalizing is irreversible in this review workflow.</p>
        <label className="check review-confirm"><input type="checkbox" checked={compared} disabled={locked||!original||!complete} onChange={e=>setCompared(e.target.checked)}/>I compared every candidate with the original document and checked all selected corrections.</label>
        <button className="button primary full" disabled={locked||!original||!complete||!compared}>{busy?'Checking review state…':`Finalize review: ${approved} approved, ${rejected} excluded`}</button>
      </form>
    </div>
  </Modal>;
}
