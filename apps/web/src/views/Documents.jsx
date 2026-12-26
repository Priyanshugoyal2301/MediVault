import PrescriptionReview from './PrescriptionReview';
import React, {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {Download, FileText, Plus, RefreshCw, Trash2, UploadCloud} from 'lucide-react';
import {downloadDocument, request, scoped} from '../api';
import {Badge, dateText, Empty, ErrorNotice, Field, Modal, SectionTitle} from '../components/UI';

export default function Documents(props) {
  // Keep open details and write dialogs bound to the current patient and rights.
  const {id,writable_scopes}=props.patient;
  const viewKey=JSON.stringify([id,writable_scopes.includes('documents'),writable_scopes.includes('medications')]);
  return <PatientDocuments key={viewKey} {...props}/>;
}

function PatientDocuments({patient, rows, reload}) {
  const [reviewing,setReviewing] = useState(false); const [savedMessage,setSavedMessage] = useState('');
  const [uploading,setUploading] = useState(false); const [detail,setDetail] = useState(null); const [confirm,setConfirm] = useState(null);
  const [error,setError] = useState(''); const [busy,setBusy] = useState(false); const [search,setSearch] = useState(''); const [locale,setLocale] = useState('en');
  const [opening,setOpening] = useState(false); const [pollError,setPollError] = useState('');
  const active = useRef(true); const openRequest = useRef(null); const listInFlight = useRef(false); const detailPoll = useRef(null);
  useLayoutEffect(()=>{
    active.current=true;
    return()=>{active.current=false;openRequest.current?.abort();openRequest.current=null;detailPoll.current?.abort();};
  },[]);
  useEffect(()=>{
    if(!rows.some(r=>['pending','processing'].includes(r.parsed_status)))return;
    let cancelled=false,timer;
    async function refresh(){
      if(!cancelled&&!listInFlight.current){
        listInFlight.current=true;
        try{await reload();}
        catch(e){if(!cancelled)setError(e);}
        finally{listInFlight.current=false;}
      }
      if(!cancelled)timer=setTimeout(refresh,5000);
    }
    timer=setTimeout(refresh,5000);
    return()=>{cancelled=true;clearTimeout(timer);};
  },[rows,reload]);
  useEffect(()=>{
    if(!detail || !['pending','processing'].includes(detail.parsed_status))return;
    let cancelled=false,timer;
    const controller=new AbortController();
    detailPoll.current=controller;
    async function refresh(){
      if(cancelled||controller.signal.aborted)return;
      try{
        const result=await request(scoped(`/reports/${detail.id}`,patient.id),{signal:controller.signal});
        if(!cancelled&&!controller.signal.aborted){setDetail(result);setPollError('');}
      }catch(e){if(!cancelled&&!controller.signal.aborted)setPollError(e);}
      finally{if(!cancelled&&!controller.signal.aborted)timer=setTimeout(refresh,2500);}
    }
    timer=setTimeout(refresh,2500);
    return()=>{cancelled=true;controller.abort();clearTimeout(timer);if(detailPoll.current===controller)detailPoll.current=null;};
  },[detail?.id,detail?.parsed_status,patient.id]);
  const canWrite = patient.writable_scopes.includes('documents');
  function closeDetail(){detailPoll.current?.abort();setDetail(null);setPollError('');}
  async function open(id){
    openRequest.current?.abort();
    const controller=new AbortController();
    openRequest.current=controller;
    closeDetail();setReviewing(false);setConfirm(null);setError('');setOpening(true);
    try{
      const result=await request(scoped(`/reports/${id}`,patient.id),{signal:controller.signal});
      if(active.current&&openRequest.current===controller)setDetail(result);
    }catch(e){if(active.current&&openRequest.current===controller)setError(e);}
    finally{if(active.current&&openRequest.current===controller){openRequest.current=null;setOpening(false);}}
  }
  async function upload(e){e.preventDefault();setBusy(true);setError('');const form=new FormData(e.currentTarget);if(!form.get('document_date'))form.delete('document_date');try{await request(scoped('/reports',patient.id),{method:'POST',body:form});if(active.current){setUploading(false);await reload();}}catch(e){if(active.current)setError(e);}finally{if(active.current)setBusy(false);}}
  async function remove(){setBusy(true);try{await request(scoped(`/reports/${confirm.id}`,patient.id),{method:'DELETE'});if(active.current){closeDetail();setConfirm(null);await reload();}}catch(e){if(active.current)setError(e);}finally{if(active.current)setBusy(false);}}
  async function retry(id){setBusy(true);try{await request(scoped(`/reports/${id}/retry`,patient.id),{method:'POST'});if(active.current){closeDetail();await reload();}}catch(e){if(active.current)setError(e);}finally{if(active.current)setBusy(false);}}
  const filtered=rows.filter(r=>r.original_filename.toLowerCase().includes(search.toLowerCase()));
  return <><SectionTitle title="Documents" action={canWrite && <button className="button primary" disabled={opening} onClick={()=>{setUploading(true);setError('');}}><Plus size={17}/>Upload document</button>}>Prescriptions, reports and discharge summaries, safely kept in one place.</SectionTitle><ErrorNotice error={error}/>{opening&&<p role="status" className="muted">Opening document…</p>}<section className="panel"><div className="list-toolbar"><span>{rows.length} documents</span><input aria-label="Search documents" placeholder="Search documents…" value={search} onChange={e=>setSearch(e.target.value)}/></div>{filtered.length ? filtered.map(row=><article className="record-row" key={row.id}><span className="record-icon"><FileText size={22}/></span><div className="record-body"><button className="record-link" onClick={()=>open(row.id)}>{row.original_filename}</button><p>{row.document_kind || 'Report'} · {row.document_date ? `Document date ${dateText(row.document_date)}` : 'Document date not recorded'}</p><div className="record-meta"><Badge tone={row.parsed_status==='failed'?'warning':row.parsed_status==='complete'?'success':'neutral'}>{({complete:'Ready to review',failed:'Needs attention',pending:'Queued',processing:'Reading document'})[row.parsed_status]}</Badge><span>Uploaded {dateText(row.uploaded_at)}</span></div></div><button className="button small" onClick={()=>open(row.id)}>Open</button></article>) : <Empty icon={FileText} title={search?'No matching documents':'Your documents belong together'}>Upload a prescription or report to start your health history. Originals remain available even when text extraction needs help.</Empty>}</section>
    {savedMessage && <div className="notice success" role="status">{savedMessage}<button className="text-action" onClick={()=>setSavedMessage('')}>Dismiss</button></div>}{reviewing && detail && <PrescriptionReview report={detail} patient={patient} onClose={()=>setReviewing(false)} onSaved={async result=>{if(!active.current)return;setSavedMessage(`${result.saved_count} reviewed medicines saved. Open Medications or Consultation summary to see them.`);setReviewing(false);closeDetail();await reload();}}/>}{uploading && <Modal title="Add a document" onClose={()=>{if(!busy)setUploading(false);}}><form onSubmit={upload}><div className="upload-box"><UploadCloud size={32}/><strong>Choose a clear document</strong><p>PDF, JPG, PNG, TIFF or WebP · up to 20 MB</p><input aria-label="Document file" type="file" name="file" required accept=".pdf,.jpg,.jpeg,.png,.tif,.tiff,.webp" onChange={e=>{e.target.setCustomValidity(e.target.files[0]?.size>20*1024*1024 ? 'Choose a file smaller than 20 MB.':'');}}/></div><Field label="Document type"><select name="document_kind" required defaultValue=""><option value="" disabled>Choose document type</option><option value="report">Lab report</option><option value="prescription">Prescription</option><option value="discharge">Discharge summary</option><option value="other">Other medical document</option></select></Field><Field label="Date on the document" name="document_date" type="date" help="Leave blank if unknown. The upload date is stored separately."/><p className="form-help"><a href="/test-documents/medivault-test-documents.zip" download>Download fictional test prescriptions and reports</a>. These samples contain no real patient information and are not medical advice.</p><p className="form-help">For {patient.display_name}. Extracted text can contain errors. Always check it against the original before adding medication details.</p><ErrorNotice error={error}/><button className="button primary full" disabled={busy}>{busy?'Uploading…':'Upload to vault'}</button></form></Modal>}
    {detail && !confirm && !reviewing && <Modal title={detail.original_filename} onClose={()=>{if(!busy)closeDetail();}}><div className="button-row"><button className="button" onClick={async()=>{try{await downloadDocument(detail.id,patient.id,detail.original_filename);}catch(e){setError(e);}}}><Download size={16}/>Download original</button>{canWrite && <button className="button danger" disabled={busy} onClick={()=>setConfirm(detail)}><Trash2 size={16}/>Delete</button>}</div><ErrorNotice error={error}/><ErrorNotice error={pollError}/>{['pending','processing'].includes(detail.parsed_status)&&<p role="status" className="muted">{detail.parsed_status==='pending'?'Waiting to read this document…':'Reading this document…'} You can close this view and return later.</p>}<div className="notice">Check extracted information against your original. A lab value alone does not establish a diagnosis. Prescription text does not confirm that a medicine is being taken.</div>{detail.parsed_status==='failed' && <div className="notice warning"><p>{detail.processing_note || "Automatic reading could not finish. You can still download the original and record the details manually."}</p>{canWrite && <button className="button" disabled={busy} onClick={()=>retry(detail.id)}><RefreshCw size={16}/>Retry extraction</button>}</div>}{detail.parsed_status!=="failed" && detail.processing_note && <div className="notice warning">{detail.processing_note}</div>}{detail.parsed_status==='complete' && canWrite && patient.writable_scopes.includes('medications') && <section className="notice"><h3>Review medication entries from this document</h3><p>If medication information is present, compare suggested rows with the original, correct them, and choose which medicines to save.</p><button className="button primary" onClick={()=>setReviewing(true)}>Review medicines</button></section>}{detail.extracted_text && <section><h3>Extracted text · review required</h3><pre className="ocr-text">{detail.extracted_text}</pre></section>}{detail.values.length>0 ? <><p className="notice warning">Automatically extracted lab values are not human-reviewed. Compare them with the original before relying on them.</p><Field label="Explanation language"><select value={locale} onChange={e=>setLocale(e.target.value)}><option value="en">English</option><option value="hi">हिन्दी</option></select></Field>{detail.values.map(value=><article className="lab-result" key={value.id}><div><h3>{value.test_name}</h3><strong>{value.value_numeric ?? value.value_text} {value.unit}</strong></div><p className="muted">Report reference: {value.reference_range_text || [value.reference_range_low,value.reference_range_high].filter(v=>v!=null).join(' – ') || 'Not available'} · {dateText(value.date_of_test)}</p><p lang={locale}>{(locale==='hi'?value.explanation_hi:value.explanation_en) || 'No plain-language explanation is available for this result.'}</p></article>)}</> : !detail.extracted_text && <p className="muted">No structured lab values available. Open the original document to review its contents.</p>}</Modal>}
    {confirm && <Modal title="Delete this document?" onClose={()=>{if(!busy)setConfirm(null);}}><p>This removes {confirm.original_filename}, its extracted lab values, and related lab timeline entries. Your manually recorded care history remains.</p><ErrorNotice error={error}/><div className="form-actions"><button className="button" disabled={busy} onClick={()=>setConfirm(null)}>Keep document</button><button className="button danger" disabled={busy} onClick={remove}>{busy?'Deleting…':'Delete permanently'}</button></div></Modal>}</>;
}
