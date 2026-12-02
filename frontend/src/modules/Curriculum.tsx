import { useEffect, useMemo, useState } from "react";
import {
  HiOutlineAcademicCap,
  HiOutlineArrowPath,
  HiOutlineBookOpen,
  HiOutlineCheckCircle,
  HiOutlineClipboardDocumentList,
  HiOutlineClock,
  HiOutlinePlus,
  HiOutlineSquares2X2,
} from "react-icons/hi2";
import { api } from "../api";
import { Empty, Modal, PageHead, Pill, Spinner } from "./kit";

const initial = {
  code: "",
  title: "",
  dept_code: "",
  program_id: "",
  credits: 3,
  semester: 1,
  regulation: "R2023",
  course_type: "Core",
  category: "Professional Core",
  ltp: "3-0-0",
  prerequisite: "",
  description: "",
  effective_term: "",
  rationale: "",
};
const semesterNames = [
  "Foundation",
  "Exploration",
  "Application",
  "Integration",
  "Advanced study",
  "Practice",
  "Specialisation",
  "Capstone",
];

export default function Curriculum() {
  const [courses, setCourses] = useState<any[] | null>(null),
    [workflow, setWorkflow] = useState<any>(null),
    [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [saving, setSaving] = useState(false),
    [show, setShow] = useState(false),
    [selected, setSelected] = useState<any>(null),
    [reason, setReason] = useState(""),
    [filter, setFilter] = useState("ALL"),
    [form, setForm] = useState<any>(initial);
  const [department, setDepartment] = useState(""),
    [program, setProgram] = useState(""),
    [regulation, setRegulation] = useState(""),
    [semester, setSemester] = useState(""),
    [openSemester, setOpenSemester] = useState<number | null>(null);
  async function load() {
    try {
      setError("");
      const [catalog, queue] = await Promise.all([
        api.courses(),
        api.curriculumProposals(),
      ]);
      const liveCourses = catalog.courses || [],
        availablePrograms = queue.programs || [];
      const firstMapped = availablePrograms.find((item: any) =>
        liveCourses.some((course: any) => course.program === item.name),
      );
      setCourses(liveCourses);
      setProgram(
        (current) =>
          current ||
          firstMapped?.name ||
          availablePrograms[0]?.name ||
          Array.from(new Set(liveCourses.map((x: any) => x.program)))
            .filter(Boolean)
            .sort()[0] ||
          "",
      );
      setWorkflow(queue);
    } catch (e: any) {
      setError(e.message || "Unable to load curriculum data");
      setCourses([]);
    }
  }
  useEffect(() => {
    load();
  }, []);
  const departments = useMemo(
      () =>
        Array.from(new Set((courses || []).map((x) => x.dept)))
          .filter(Boolean)
          .sort(),
      [courses],
    ),
    availablePrograms = workflow?.programs || [],
    regulations = useMemo(
      () =>
        Array.from(new Set((courses || []).map((x) => x.regulation)))
          .filter(Boolean)
          .sort(),
      [courses],
    );
  const filtered = useMemo(
    () =>
      (courses || []).filter(
        (x) =>
          (!department || x.dept === department) &&
          (!program || x.program === program) &&
          (!regulation || x.regulation === regulation) &&
          (!semester || Number(x.semester) === Number(semester)),
      ),
    [courses, department, program, regulation, semester],
  );
  const groups = useMemo(
      () =>
        Array.from({ length: 8 }, (_, index) => {
          const number = index + 1,
            items = filtered.filter((x) => Number(x.semester) === number);
          return {
            number,
            courses: items,
            credits: items.reduce((sum, x) => sum + Number(x.credits || 0), 0),
          };
        }),
      [filtered],
    ),
    populatedSemesters = groups.filter((group) => group.courses.length).length,
    allProposals = workflow?.proposals || [];
  const pending = allProposals.filter((x: any) =>
      ["SUBMITTED", "RESUBMITTED"].includes(x.state),
    ),
    overdue = pending.filter(
      (x: any) => x.due_at && new Date(x.due_at).getTime() < Date.now(),
    ),
    proposals = allProposals.filter(
      (x: any) =>
        filter === "ALL" ||
        (filter === "OVERDUE" ? overdue.includes(x) : x.state === filter),
    ),
    totalCredits = filtered.reduce((sum, x) => sum + Number(x.credits || 0), 0),
    completion = Math.round((populatedSemesters / 8) * 100);
  const clearFilters = () => {
    setDepartment("");
    setRegulation("");
    setSemester("");
  };
  const closeProposalForm = () => {
    if (saving) return;
    setShow(false);
    setForm(initial);
  };
  async function submit() {
    const code = form.code.trim().toUpperCase();
    if (!code || !form.title.trim() || !form.dept_code || !form.program_id || !form.effective_term.trim() || !form.rationale.trim()) {
      setError("Complete the subject code, title, department, programme, effective term, and academic rationale.");
      return;
    }
    if ((courses || []).some(course => course.code.trim().toUpperCase() === code && course.id !== form.course_id)) {
      setError(`Subject code '${code}' already exists. Choose a different code for a new subject.`);
      return;
    }
    setSaving(true);
    setError("");
    setMessage("");
    try {
      const created = await api.createCurriculumProposal({ ...form, code, title: form.title.trim(), effective_term: form.effective_term.trim(), rationale: form.rationale.trim() });
      const submitted = await api.submitCurriculumProposal(
        created.proposal.id,
        created.proposal.status_version,
      );
      setShow(false);
      setForm(initial);
      setMessage(
        `${submitted.proposal.title} was submitted to Dean Academics for review.`,
      );
      void load();
    } catch (e: any) {
      setError(e.message || "Could not submit curriculum proposal");
    } finally {
      setSaving(false);
    }
  }
  async function decide(action: string, decisionReason = reason) {
    if (!selected) return;
    if (action !== "approve" && !decisionReason.trim()) {
      setError("A reason is required for this decision");
      return;
    }
    setSaving(true);
    try {
      await api.decideCurriculumProposal(
        selected.id,
        action,
        selected.status_version,
        decisionReason || "Dean curriculum approval",
      );
      setSelected(null);
      setReason("");
      await load();
    } catch (e: any) {
      setError(e.message || "Could not record curriculum decision");
    } finally {
      setSaving(false);
    }
  }
  async function resubmit(proposal: any) {
    setSaving(true);
    try {
      await api.submitCurriculumProposal(proposal.id, proposal.status_version);
      setSelected(null);
      await load();
    } catch (e: any) {
      setError(e.message || "Could not resubmit curriculum proposal");
    } finally {
      setSaving(false);
    }
  }
  if (!courses) return <Spinner />;
  return (
    <div className="curriculum-page curriculum-v2 fade-in">
      <PageHead
        title="Curriculum Governance"
        sub="A controlled view of programme structure, academic changes, and approval readiness."
        right={
          <div className="curriculum-actions">
            {workflow?.can_propose && (
              <button className="btn btn-crimson" onClick={() => { setError(""); setShow(true) }}>
                <HiOutlinePlus /> New proposal
              </button>
            )}
            <button className="btn btn-out curriculum-refresh" onClick={load}>
              <HiOutlineArrowPath /> Refresh
            </button>
          </div>
        }
      />
      {message && <div className="calendar-banner success">{message}</div>}
      {error && <div className="calendar-banner warn">{error}</div>}
      <section className="curriculum-hero">
        <div className="curriculum-hero-copy">
          <span className="curriculum-eyebrow">
            <HiOutlineAcademicCap /> Academic blueprint
          </span>
          <h2>{program || "Curriculum overview"}</h2>
          <p>
            {regulation
              ? `${regulation} regulation`
              : "Current approved structure"}{" "}
            <i /> {filtered.length} published courses across{" "}
            {populatedSemesters} semesters
          </p>
        </div>
        <div className="curriculum-completeness">
          <div
            className="curriculum-completeness-ring"
            style={
              { "--progress": `${completion * 3.6}deg` } as React.CSSProperties
            }
          >
            <strong>{completion}%</strong>
            <span>mapped</span>
          </div>
          <div>
            <b>Structure coverage</b>
            <small>
              {populatedSemesters === 8
                ? "All semesters have approved courses"
                : `${8 - populatedSemesters} semester${8 - populatedSemesters === 1 ? "" : "s"} need attention`}
            </small>
          </div>
        </div>
      </section>
      <section className="curriculum-filters card">
        <div className="curriculum-filter-title">
          <HiOutlineSquares2X2 />
          <span>View curriculum</span>
          <small>Refine the academic scope</small>
        </div>
        <label>
          Programme
          <select
            className="select"
            value={program}
            onChange={(e) => setProgram(e.target.value)}
          >
            {availablePrograms.map((item: any) => (
              <option key={item.id} value={item.name}>
                {item.code} - {item.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Department
          <select
            className="select"
            value={department}
            onChange={(e) => setDepartment(e.target.value)}
          >
            <option value="">All departments</option>
            {departments.map((x) => (
              <option key={String(x)}>{String(x)}</option>
            ))}
          </select>
        </label>
        <label>
          Regulation
          <select
            className="select"
            value={regulation}
            onChange={(e) => setRegulation(e.target.value)}
          >
            <option value="">All regulations</option>
            {regulations.map((x) => (
              <option key={String(x)}>{String(x)}</option>
            ))}
          </select>
        </label>
        <label>
          Semester
          <select
            className="select"
            value={semester}
            onChange={(e) => setSemester(e.target.value)}
          >
            <option value="">All semesters</option>
            {Array.from({ length: 8 }, (_, index) => index + 1).map((x) => (
              <option key={x} value={x}>
                Semester {x}
              </option>
            ))}
          </select>
        </label>
        {(department || regulation || semester) && (
          <button className="curriculum-reset" onClick={clearFilters}>
            Clear filters
          </button>
        )}
      </section>
      <section className="curriculum-kpis">
        <Metric
          icon={<HiOutlineBookOpen />}
          label="Approved courses"
          value={filtered.length}
          note="within selected scope"
        />
        <Metric
          icon={<HiOutlineClipboardDocumentList />}
          label="Total credits"
          value={totalCredits}
          note="across visible semesters"
        />
        <Metric
          icon={<HiOutlineClock />}
          label="Awaiting decision"
          value={pending.length}
          note={
            overdue.length
              ? `${overdue.length} overdue review${overdue.length > 1 ? "s" : ""}`
              : "all reviews on track"
          }
          tone={overdue.length ? "alert" : "amber"}
          onClick={() => setFilter(overdue.length ? "OVERDUE" : "SUBMITTED")}
        />
        <Metric
          icon={<HiOutlineCheckCircle />}
          label="Approved changes"
          value={allProposals.filter((x: any) => x.state === "APPROVED").length}
          note="recorded in governance"
          tone="green"
          onClick={() => setFilter("APPROVED")}
        />
      </section>
      <div className="curriculum-layout">
        <section className="curriculum-structure card">
          <header>
            <div>
              <span className="panel-kicker">Programme map</span>
              <h2>Semester pathway</h2>
              <p>
                Open a semester to inspect its approved course inventory and
                prerequisites.
              </p>
            </div>
            <span className="curriculum-structure-state">
              {populatedSemesters}/8 mapped
            </span>
          </header>
          <div className="curriculum-semester-list">
            {groups.map((g) => (
              <section
                className={`curriculum-semester ${g.courses.length ? "has-courses" : "is-empty"} ${openSemester === g.number ? "open" : ""}`}
                key={g.number}
              >
                <button
                  className="curriculum-semester-head"
                  onClick={() =>
                    setOpenSemester(openSemester === g.number ? null : g.number)
                  }
                  aria-expanded={openSemester === g.number}
                >
                  <span className="semester-number">
                    {String(g.number).padStart(2, "0")}
                  </span>
                  <span className="semester-copy">
                    <b>Semester {g.number}</b>
                    <small>{semesterNames[g.number - 1]}</small>
                  </span>
                  <em>
                    {g.courses.length
                      ? `${g.courses.length} courses / ${g.credits} credits`
                      : "Awaiting mapping"}
                  </em>
                  <b className="semester-toggle">
                    {openSemester === g.number ? "-" : "+"}
                  </b>
                </button>
                {openSemester === g.number &&
                  (g.courses.length ? (
                    <div className="curriculum-table-wrap">
                      <table className="tbl curriculum-table">
                        <thead>
                          <tr>
                            <th>Course</th>
                            <th>Type</th>
                            <th>Credits</th>
                            <th>Prerequisite</th>
                            <th>Category</th>
                          </tr>
                        </thead>
                        <tbody>
                          {g.courses.map((x) => (
                            <tr key={x.id}>
                              <td>
                                <b className="mono">{x.code}</b>
                                <span className="course-title">{x.title}</span>
                              </td>
                              <td>
                                <span className="course-type">
                                  {x.course_type || "Course"}
                                </span>
                              </td>
                              <td>
                                <b>{x.credits}</b>
                              </td>
                              <td>{x.prerequisite || "-"}</td>
                              <td>{x.category || "-"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <div className="curriculum-semester-empty">
                      <HiOutlineBookOpen />
                      <div>
                        <b>No approved courses mapped</b>
                        <span>
                          The academic unit can submit a governed proposal to
                          build this semester.
                        </span>
                      </div>
                    </div>
                  ))}
              </section>
            ))}
          </div>
        </section>
        <aside className="curriculum-summary card">
          <div className="curriculum-proposal-head">
            <div>
              <span className="panel-kicker">Decision desk</span>
              <h2>Change requests</h2>
              <p className="hint">Review evidence before you decide.</p>
            </div>
            <select
              className="select"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              aria-label="Filter curriculum proposals"
            >
              <option value="ALL">All requests</option>
              <option value="SUBMITTED">Pending decision</option>
              <option value="OVERDUE">Overdue</option>
              <option value="APPROVED">Approved</option>
              <option value="DRAFT">Draft</option>
            </select>
          </div>
          <div className="curriculum-proposal-list">
            {proposals.map((x: any) => (
              <button
                className="curriculum-proposal-row"
                key={x.id}
                onClick={() => {
                  setSelected(x);
                  setReason("");
                }}
              >
                <span className="proposal-mark">
                  <HiOutlineClipboardDocumentList />
                </span>
                <span className="proposal-copy">
                  <b>{x.payload?.code || x.title}</b>
                  <small>{x.payload?.title || x.title}</small>
                  <em>
                    {x.payload?.effective_term || "Term not specified"} /{" "}
                    {x.payload?.dept_code || "Institution scope"}
                  </em>
                </span>
                <span className="proposal-status">
                  <Pill s={x.state} />
                  <span aria-hidden="true">&rarr;</span>
                </span>
              </button>
            ))}
            {!proposals.length && (
              <Empty icon="-" text="No curriculum changes match this view." />
            )}
          </div>
        </aside>
      </div>
      {show && (
        <ProposalForm
          form={form}
          setForm={setForm}
          workflow={workflow}
          error={error}
          saving={saving}
          onClose={closeProposalForm}
          onSubmit={submit}
        />
      )}
      {selected && (
        <CurriculumReview
          proposal={selected}
          canDecide={workflow?.can_decide}
          canResubmit={
            workflow?.can_propose &&
            ["RETURNED", "CLARIFICATION_REQUIRED"].includes(selected.state)
          }
          saving={saving}
          reason={reason}
          setReason={setReason}
          onClose={() => setSelected(null)}
          onDecide={decide}
          onResubmit={resubmit}
        />
      )}
    </div>
  );
}
function Metric({ icon, label, value, note, tone = "", onClick }: any) {
  const Tag: any = onClick ? "button" : "section";
  return (
    <Tag className={`curriculum-metric ${tone}`} onClick={onClick}>
      <span className="metric-icon">{icon}</span>
      <span>
        <small>{label}</small>
        <b>{value}</b>
        <em>{note}</em>
      </span>
      {onClick && <span className="metric-arrow">&rarr;</span>}
    </Tag>
  );
}
function Check({ label, value }: any) {
  return (
    <div className="curriculum-check">
      <span>{label}</span>
      <b>{value || "-"}</b>
    </div>
  );
}
function Field({ label, help, children }: any) {
  return (
    <div className="form-row">
      <label>{label}</label>
      {help && <small className="hint">{help}</small>}
      {children}
    </div>
  );
}
function ProposalForm({
  form,
  setForm,
  workflow,
  error,
  saving,
  onClose,
  onSubmit,
}: any) {
  const department = (workflow?.proposal_departments || []).find(
    (item: any) => item.code === form.dept_code,
  );
  const programs = (workflow?.programs || []).filter(
    (item: any) => !department || item.dept_id === department.id,
  );
  return (
    <Modal
      title="New curriculum proposal"
      className="curriculum-proposal-form-modal"
      onClose={onClose}
      footer={
        <>
          <button className="btn btn-out" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn btn-crimson"
            disabled={saving}
            onClick={onSubmit}
          >
            {saving ? "Submitting..." : "Submit for approval"}
          </button>
        </>
      }
    >
      {error && <div className="calendar-banner warn" role="alert">{error}</div>}
      <p className="hint" style={{ marginTop: 0 }}>
        Use a unique subject code within this institute. A code already used by another department cannot create a new subject.
      </p>
      <div className="grid-2">
        <Field label="Course code">
          <input
            className="inp"
            value={form.code}
            placeholder="Example: CSAI301"
            onChange={(e) =>
              setForm({ ...form, code: e.target.value.toUpperCase() })
            }
          />
        </Field>
        <Field label="Course title">
          <input
            className="inp"
            value={form.title}
            placeholder="Example: Machine Learning Fundamentals"
            onChange={(e) => setForm({ ...form, title: e.target.value })}
          />
        </Field>
        <Field label="Department">
          <select
            className="select"
            value={form.dept_code}
            onChange={(e) =>
              setForm({ ...form, dept_code: e.target.value, program_id: "" })
            }
          >
            <option value="" disabled>
              Select department
            </option>
            {(workflow?.proposal_departments || []).map((d: any) => (
              <option key={d.id} value={d.code}>
                {d.code} - {d.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Programme / branch">
          <select
            className="select"
            value={form.program_id}
            disabled={!form.dept_code}
            onChange={(e) => setForm({ ...form, program_id: e.target.value })}
          >
            <option value="" disabled>
              Select programme
            </option>
            {programs.map((p: any) => (
              <option key={p.id} value={p.id}>
                {p.code} - {p.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Effective term">
          <input
            className="inp"
            value={form.effective_term}
            placeholder="Example: 2026-27 / Semester 1"
            onChange={(e) =>
              setForm({ ...form, effective_term: e.target.value })
            }
          />
        </Field>
        <Field label="Credits">
          <input
            className="inp"
            type="number"
            min="1"
            value={form.credits}
            onChange={(e) =>
              setForm({ ...form, credits: Number(e.target.value) })
            }
          />
        </Field>
        <Field label="Semester">
          <input
            className="inp"
            type="number"
            min="1"
            max="8"
            value={form.semester}
            onChange={(e) =>
              setForm({ ...form, semester: Number(e.target.value) })
            }
          />
        </Field>
      </div>
      <Field
        label="Academic rationale"
        help="Explain the expected academic value, learner impact, and programme outcome contribution."
      >
        <textarea
          className="inp"
          rows={4}
          value={form.rationale}
          placeholder="Why is this curriculum change needed?"
          onChange={(e) => setForm({ ...form, rationale: e.target.value })}
        />
      </Field>
    </Modal>
  );
}
function CurriculumReview({
  proposal,
  canDecide,
  canResubmit,
  saving,
  reason,
  setReason,
  onClose,
  onDecide,
  onResubmit,
}: any) {
  const [returnOpen, setReturnOpen] = useState(false),
    [returnReason, setReturnReason] = useState(""),
    [returnError, setReturnError] = useState("");
  const payload = proposal.payload || {},
    events = proposal.events || [],
    pending = ["SUBMITTED", "RESUBMITTED"].includes(proposal.state),
    latest = events[events.length - 1],
    implementation = proposal.implementation_status || {};
  const statusText: Record<string, string> = {
    DRAFT: "Draft - not submitted for review",
    SUBMITTED: "Pending dean decision",
    RESUBMITTED: "Resubmitted - pending decision",
    APPROVED: "Approved - curriculum change recorded",
    REJECTED: "Rejected - no change will be applied",
    RETURNED: "Returned for revision",
    CLARIFICATION_REQUIRED: "Clarification requested",
    ESCALATED: "Escalated for institutional decision",
  };
  const impactRows = [
    {
      label: "Affected batches",
      detail: payload.effective_term
        ? `Future cohorts from ${payload.effective_term}`
        : "Future cohorts not specified",
      complete: Boolean(payload.effective_term),
    },
    {
      label: "Course record",
      ...(implementation.course || {
        complete: false,
        detail: "Created only after approval",
      }),
    },
    {
      label: "CO / PO mapping",
      ...(implementation.outcomes || {
        complete: false,
        detail: "Not configured",
      }),
    },
    {
      label: "Faculty and timetable",
      ...(implementation.delivery || {
        complete: false,
        detail: "Not planned",
      }),
    },
  ];
  const returnForRevision = () => {
    if (!returnReason.trim()) {
      setReturnError(
        "Enter a clear reason for the HOD to revise this proposal.",
      );
      return;
    }
    onDecide("return", returnReason.trim());
  };
  return (
    <>
      <Modal
        title="Curriculum proposal review"
        className="curriculum-review-modal"
        onClose={onClose}
        footer={
          <>
            <button className="btn btn-out" onClick={onClose}>
              Close
            </button>
            {canResubmit && (
              <button
                className="btn btn-crimson"
                disabled={saving}
                onClick={() => onResubmit(proposal)}
              >
                Resubmit
              </button>
            )}
            {canDecide && pending && (
              <>
                <button
                  className="btn btn-out"
                  disabled={saving || !reason.trim()}
                  title={reason.trim() ? "Request clarification" : "Enter a decision rationale first"}
                  onClick={() => onDecide("clarification")}
                >
                  Request clarification
                </button>
                <button
                  className="btn btn-out"
                  disabled={saving}
                  onClick={() => {
                    setReturnReason("");
                    setReturnError("");
                    setReturnOpen(true);
                  }}
                >
                  Return for revision
                </button>
                <button
                  className="btn btn-rose"
                  disabled={saving || !reason.trim()}
                  title={reason.trim() ? "Reject proposal" : "Enter a decision rationale first"}
                  onClick={() => onDecide("reject")}
                >
                  Reject
                </button>
                <button
                  className="btn btn-crimson"
                  disabled={saving}
                  onClick={() => onDecide("approve")}
                >
                  Approve
                </button>
              </>
            )}
          </>
        }
      >
        <div className="curriculum-review">
          <section
            className={`curriculum-review-status ${String(proposal.state).toLowerCase()}`}
          >
            <div>
              <span>Proposal status</span>
              <h3>{statusText[proposal.state] || proposal.state}</h3>
            </div>
            <Pill s={proposal.state} />
          </section>
          <div className="curriculum-review-context">
            <span>
              Submitted by office {proposal.submitted_office_n || "-"}
            </span>
            <span>
              {proposal.due_at
                ? `Decision due ${new Date(proposal.due_at).toLocaleDateString()}`
                : "No decision due date"}
            </span>
            <span>Version {proposal.version_no || 1}</span>
          </div>
          <section>
            <h4>Course change summary</h4>
            <div className="curriculum-review-grid">
              <Check label="Course code" value={payload.code} />
              <Check label="Course title" value={payload.title} />
              <Check label="Department" value={payload.dept_code} />
              <Check
                label="Programme / branch"
                value={payload.program_id || proposal.program_id}
              />
              <Check label="Effective term" value={payload.effective_term} />
              <Check
                label="Credits / semester"
                value={
                  payload.credits
                    ? `${payload.credits} credits / Semester ${payload.semester}`
                    : "-"
                }
              />
              <Check label="Course type" value={payload.course_type} />
              <Check
                label="Prerequisite"
                value={payload.prerequisite || "None"}
              />
              <Check label="Regulation" value={payload.regulation} />
            </div>
          </section>
          <section className="curriculum-rationale">
            <h4>Why this change is requested</h4>
            <p>
              {payload.rationale ||
                payload.description ||
                "No rationale was supplied by the proposer."}
            </p>
          </section>
          <section>
            <h4>Academic impact and implementation</h4>
            <div className="implementation-list">
              {impactRows.map((row) => (
                <label className="curriculum-check" key={row.label}>
                  <input
                    type="checkbox"
                    checked={row.complete}
                    readOnly
                    aria-label={`${row.label}: ${row.complete ? "complete" : "not complete"}`}
                  />
                  <span>{row.label}</span>
                  <b>{row.detail}</b>
                </label>
              ))}
            </div>
          </section>
          <section>
            <h4>Proposal history</h4>
            <div className="curriculum-history">
              {events.length ? (
                events.map((event: any, index: number) => (
                  <div
                    className="curriculum-history-item"
                    key={`${event.at}-${index}`}
                  >
                    <b>
                      {event.from ? `${event.from} -> ` : ""}
                      {event.to}
                    </b>
                    <span>
                      Office {event.office_n || "-"} /{" "}
                      {event.at
                        ? new Date(event.at).toLocaleString()
                        : "Date unavailable"}
                    </span>
                    {event.reason && <p>{event.reason}</p>}
                  </div>
                ))
              ) : (
                <p className="hint">
                  No workflow history is available for this proposal.
                </p>
              )}
            </div>
          </section>
          {pending && (
            <Field
              label="Decision rationale"
              help="Required before Request clarification or Reject. Your note is retained in the proposal history and audit trail."
            >
              <textarea
                className="inp"
                rows={3}
                value={reason}
                placeholder="Add context for the HOD..."
                onChange={(e) => setReason(e.target.value)}
              />
            </Field>
          )}
          {!pending && latest?.reason && (
            <section className="curriculum-decision-note">
              <h4>Latest decision note</h4>
              <p>{latest.reason}</p>
            </section>
          )}
        </div>
      </Modal>
      {returnOpen && (
        <Modal
          title="Return curriculum proposal for revision"
          className="curriculum-proposal-form-modal"
          onClose={() => !saving && setReturnOpen(false)}
          footer={
            <>
              <button
                className="btn btn-out"
                disabled={saving}
                onClick={() => setReturnOpen(false)}
              >
                Cancel
              </button>
              <button
                className="btn btn-crimson"
                disabled={saving || !returnReason.trim()}
                onClick={returnForRevision}
              >
                {saving ? "Returning…" : "Return for revision"}
              </button>
            </>
          }
        >
          <p className="hint" style={{ marginTop: 0 }}>
            This sends the same proposal version back to its HOD. The reason is
            retained in the workflow history and audit trail.
          </p>
          {returnError && (
            <div className="calendar-banner warn">{returnError}</div>
          )}
          <Field label="Return reason">
            <textarea
              className="inp"
              rows={4}
              autoFocus
              value={returnReason}
              placeholder="Example: Confirm the course prerequisites and programme outcome mapping before resubmission."
              onChange={(e) => {
                setReturnReason(e.target.value);
                setReturnError("");
              }}
            />
          </Field>
        </Modal>
      )}
    </>
  );
}
