const BASE = import.meta.env.VITE_API_URL || '/api'

function tok() { return localStorage.getItem('icms_token') || '' }

const delay = (milliseconds: number) => new Promise(resolve => setTimeout(resolve, milliseconds))

type ReadCacheEntry = { value: any; expiresAt: number }
const readCache = new Map<string, ReadCacheEntry>()
const inFlightReads = new Map<string, Promise<any>>()
const MAX_READ_CACHE_ENTRIES = 100

function cacheTtl(path: string) {
  // Identity and navigation configuration change rarely; notification counts
  // should remain fresh. Screen data gets a brief stale-while-revalidate-like
  // reuse window so moving back to a screen does not repeat the same API call.
  if (path.startsWith('/portal/student/attendance') || path.startsWith('/hr/staff-attendance') || path.startsWith('/portal/faculty/attendance')) return 0
  if (path === '/me' || path === '/workspace') return 30_000
  if (path.startsWith('/notifications')) return 5_000
  return 15_000
}

function clearReadCache() {
  readCache.clear()
}

function serviceUnavailableError(status: number) {
  const error = new Error(
    status === 502 || status === 503 || status === 504
      ? 'ICMS is reconnecting to its services. Your data has not been changed; please try again in a moment.'
      : `Request failed (${status})`,
  ) as Error & { status?: number; transient?: boolean }
  error.status = status
  error.transient = true
  return error
}

function tokenClaims() {
  try {
    const encoded = tok().split('.')[1]
    if (!encoded) return null
    const normalized = encoded.replace(/-/g, '+').replace(/_/g, '/')
    return JSON.parse(atob(normalized.padEnd(Math.ceil(normalized.length / 4) * 4, '=')))
  } catch {
    return null
  }
}

function principalCampusTokenError() {
  const claims = tokenClaims()
  if (claims?.office_n !== 4 || claims?.scope_level !== 'campus' || !claims?.scope_ref) {
    return new Error('Principal campus scope is required for this dashboard.')
  }
  return null
}

async function requestJson(path: string, opts: RequestInit = {}) {
  const institute = new URLSearchParams(window.location.search).get('institute')
  if (institute && path.startsWith('/admissions/')) {
    path += `${path.includes('?') ? '&' : '?'}institute=${encodeURIComponent(institute)}`
  }
  const method = String(opts.method || 'GET').toUpperCase()
  // Read operations are safe to retry when Docker/network routing briefly
  // reconnects. Mutating actions are intentionally never replayed.
  const retryable = method === 'GET' || method === 'HEAD'
  let res: Response | undefined
  // A production container can take 30–60 seconds for its first migration
  // pass. Keep harmless GETs alive while nginx returns 502 during that window.
  for (let attempt = 0; attempt < (retryable ? 8 : 1); attempt += 1) {
    const headers: any = { 'Content-Type': 'application/json', ...(opts.headers || {}) }
    const t = tok()
    if (t) headers['Authorization'] = `Bearer ${t}`
    try {
      res = await fetch(`${BASE}${path}`, { ...opts, headers })
      if (![502, 503, 504].includes(res.status) || attempt === 7) break
    } catch {
      if (attempt === 7) break
    }
    await delay(Math.min(1000 * (attempt + 1), 5000))
  }
  if (!res) throw serviceUnavailableError(503)
  if (res.status === 401) {
    localStorage.removeItem('icms_token')
    localStorage.removeItem('icms_user')
    if (!path.includes('/auth/login')) window.location.reload()
  }
  const txt = await res.text()
  let data: any = {}
  if (txt) {
    try {
      data = JSON.parse(txt)
    } catch {
      // Reverse proxies and unhandled server errors can return plain text or
      // HTML. Preserve a useful message instead of leaking a JSON parse error.
      data = { detail: txt.trim() || `Request failed (${res.status})` }
    }
  }
  if (!res.ok) {
    const actionableServiceError = typeof data.detail === 'string' && (
      path.startsWith('/portal/payroll/') || path.startsWith('/institutes/faculty-onboarding'))
    if ([502, 503, 504].includes(res.status) && !actionableServiceError) throw serviceUnavailableError(res.status)
    const detail = Array.isArray(data.detail)
      ? data.detail.map((item: any) => {
          const field = Array.isArray(item.loc) ? item.loc.filter((part: any) => part !== 'body').join(' → ') : ''
          const message = item.msg || item.message || JSON.stringify(item)
          return field ? `${field}: ${message}` : message
        }).join(', ')
      : data.detail && typeof data.detail === 'object'
        ? (() => {
            const error = data.detail as { message?: unknown; msg?: unknown; missing?: unknown }
            const message = typeof error.message === 'string' ? error.message : typeof error.msg === 'string' ? error.msg : ''
            const missing = Array.isArray(error.missing) ? error.missing.filter((item): item is string => typeof item === 'string').join(', ') : ''
            return message ? (missing ? `${message}: ${missing}` : message) : JSON.stringify(data.detail)
          })()
        : data.detail
    const error = new Error(detail || `Request failed (${res.status})`) as Error & { status?: number }
    error.status = res.status
    throw error
  }
  return data
}

async function req(path: string, opts: RequestInit = {}) {
  const method = String(opts.method || 'GET').toUpperCase()
  const cacheable = method === 'GET' || method === 'HEAD'
  if (!cacheable) {
    const result = await requestJson(path, opts)
    // A successful mutation can alter cards, lists, approval counts, and
    // notifications. Clearing avoids exposing stale workflow state.
    clearReadCache()
    return result
  }

  const key = `${tok()}::${path}`
  const now = Date.now()
  const cached = readCache.get(key)
  if (cached && cached.expiresAt > now) return cached.value
  if (cached) readCache.delete(key)

  const active = inFlightReads.get(key)
  if (active) return active
  const pending = requestJson(path, opts)
    .then(data => {
      if (readCache.size >= MAX_READ_CACHE_ENTRIES) readCache.delete(readCache.keys().next().value!)
      readCache.set(key, { value: data, expiresAt: Date.now() + cacheTtl(path) })
      return data
    })
    .finally(() => inFlightReads.delete(key))
  inFlightReads.set(key, pending)
  return pending
}

async function download(path: string, filename = 'ICMS-payment-receipt.pdf') {
  const headers: Record<string, string> = {}
  const t = tok()
  if (t) headers.Authorization = `Bearer ${t}`
  const res = await fetch(`${BASE}${path}`, { headers })
  if (!res.ok) throw new Error('Could not download the PDF report')

  const url = URL.createObjectURL(await res.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

async function downloadAcademicReport(type: string, format: string) {
  const headers: Record<string, string> = {}
  const t = tok()
  if (t) headers.Authorization = `Bearer ${t}`
  const res = await fetch(`${BASE}/academics/reports/${encodeURIComponent(type)}.${encodeURIComponent(format)}`, { headers })
  if (!res.ok) throw new Error(`Could not download ${type} report (${res.status})`)

  const url = URL.createObjectURL(await res.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = `ICMS-${type}.${format}`
  link.click()
  URL.revokeObjectURL(url)
}

export const api = {
  unpaidFeeReport: (filters: Record<string,string>) => req(`/admin-reports/unpaid-fees?${new URLSearchParams(filters)}`),
  adminReportCatalog: () => req('/admin-reports'),
  downloadAdminReport: async (key: string, format: string, filters: Record<string,string> = {}) => {
    const response = await fetch(`${BASE}/admin-reports/${encodeURIComponent(key)}/download?${new URLSearchParams({format,...filters})}`, { headers: { Authorization: `Bearer ${tok()}` } })
    if (!response.ok) { const result = await response.json().catch(() => ({})); throw new Error(typeof result.detail === 'string' ? result.detail : 'Report download failed') }
    const url = URL.createObjectURL(await response.blob()); const link = document.createElement('a'); link.href=url; link.download=`ICMS-${key}-report.${format}`; link.click(); URL.revokeObjectURL(url)
  },
  adminMarksOptions: () => req('/exams/admin-marks'),
  adminAssessmentMarks: (id: string) => req(`/exams/admin-marks/${encodeURIComponent(id)}`),
  downloadMonthlyTimetable: async (filters: { month: string; faculty_id?: string; department_id?: string; search?: string; on_date?: string }) => {
    const response = await fetch(`${BASE}/academics/monthly-timetable/pdf?${new URLSearchParams(filters)}`, { headers: { Authorization: `Bearer ${tok()}` } })
    if (!response.ok) {
      const error = await response.json().catch(() => ({}))
      throw new Error(typeof error.detail === 'string' ? error.detail : 'Could not download the monthly timetable PDF')
    }
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a'); link.href = url; link.download = `ICMS-monthly-timetable-${filters.month}.pdf`; link.click(); URL.revokeObjectURL(url)
  },
  monthlyTimetable: (month: string) => req(`/academics/monthly-timetable?month=${encodeURIComponent(month)}`),
  teacherAttendanceRegister: (month: string) => req(`/hr/staff-attendance?month=${encodeURIComponent(month)}`),
  myTeacherAttendance: (month: string) => req(`/portal/faculty/attendance?month=${encodeURIComponent(month)}`),
  excelImportCatalog: () => req('/excel-import/catalog'),
  downloadExcelTemplate: async (id: string) => {
    const response = await fetch(`${BASE}/excel-import/${encodeURIComponent(id)}/template`, { headers: { Authorization: `Bearer ${tok()}` } })
    if (!response.ok) throw new Error('Unable to download Excel template')
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a'); link.href = url; link.download = `ICMS-${id}-template.xlsx`; link.click(); URL.revokeObjectURL(url)
  },
  previewExcelImport: async (id: string, file: File, attachments: File[] = []) => {
    const form = new FormData(); form.append('file', file); attachments.forEach(item => form.append('attachments', item))
    const response = await fetch(`${BASE}/excel-import/${encodeURIComponent(id)}/preview`, { method: 'POST', headers: { Authorization: `Bearer ${tok()}` }, body: form })
    const result = await response.json()
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Excel preview failed. Check the template and required values.')
    return result
  },
  createExcelImportRow: (path: string, body: any) => req(path, { method: 'POST', body: JSON.stringify(body) }),
  sectionRoomOptions: (programId = '', offeringId = '') => req(`/campus-facilities/room-options?program_id=${encodeURIComponent(programId)}&offering_id=${encodeURIComponent(offeringId)}`),
  campusFacilities: (campusId = '') => req(`/campus-facilities${campusId ? '?campus_id=' + encodeURIComponent(campusId) : ''}`),
  saveCampusBuilding: (id: string, body: any) => req(`/campus-facilities/buildings${id ? '/' + encodeURIComponent(id) : ''}`, { method: id ? 'PUT' : 'POST', body: JSON.stringify(body) }),
  saveCampusRoom: (building: string, id: string, body: any) => req(`/campus-facilities/buildings/${encodeURIComponent(building)}/rooms${id ? '/' + encodeURIComponent(id) : ''}`, { method: id ? 'PUT' : 'POST', body: JSON.stringify(body) }),
  loadCampusFacilitiesDemo: (campusId = '') => req(`/campus-facilities/demo${campusId ? '?campus_id=' + encodeURIComponent(campusId) : ''}`, { method: 'POST' }),
  campusGroups: () => req('/campus-groups'),
  campusGroup: (id: string) => req(`/campus-groups/${encodeURIComponent(id)}`),
  createCampusGroup: (body: any) => req('/campus-groups', { method: 'POST', body: JSON.stringify(body) }),
  linkCampusCollege: (id: string, institute_id: string) => req(`/campus-groups/${encodeURIComponent(id)}/colleges`, { method: 'POST', body: JSON.stringify({ institute_id }) }),
  grantCampusLeader: (id: string, body: any) => req(`/campus-groups/${encodeURIComponent(id)}/leaders`, { method: 'POST', body: JSON.stringify(body) }),
  revokeCampusLeader: (id: string, institute: string, user: string) => req(`/campus-groups/${encodeURIComponent(id)}/leaders/${encodeURIComponent(institute)}/${encodeURIComponent(user)}`, { method: 'DELETE' }),
  frontdeskDashboard: () => req('/frontdesk/dashboard'),
  frontdeskVisitors: (status = '', q = '') => req(`/frontdesk/visitors?status=${encodeURIComponent(status)}&q=${encodeURIComponent(q)}`),
  createFrontdeskVisitor: (body: any) => req('/frontdesk/visitors', { method: 'POST', body: JSON.stringify(body) }),
  updateFrontdeskVisitor: (id: string, body: any) => req(`/frontdesk/visitors/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  frontdeskVisitorStatus: (id: string, status: string) => req(`/frontdesk/visitors/${id}/status`, { method: 'POST', body: JSON.stringify({ status }) }),
  deleteFrontdeskVisitor: (id: string) => req(`/frontdesk/visitors/${id}`, { method: 'DELETE' }),
  validateFrontdeskPass: (pass: string) => req(`/frontdesk/passes/${encodeURIComponent(pass)}/validate`),
  scanFrontdeskPass: (pass: string) => req(`/frontdesk/passes/${encodeURIComponent(pass)}/scan`, { method: 'POST' }),
  frontdeskAppointments: (status = '') => req(`/frontdesk/appointments?status=${encodeURIComponent(status)}`),
  createFrontdeskAppointment: (body: any) => req('/frontdesk/appointments', { method: 'POST', body: JSON.stringify(body) }),
  frontdeskTickets: (status = '') => req(`/frontdesk/tickets?status=${encodeURIComponent(status)}`),
  createFrontdeskTicket: (body: any) => req('/frontdesk/tickets', { method: 'POST', body: JSON.stringify(body) }),
  frontdeskCalls: () => req('/frontdesk/calls'),
  frontdeskDirectory: () => req('/frontdesk/directory'),
  frontdeskEmployees: () => req('/frontdesk/employees'),
  frontdeskDelegations: () => req('/frontdesk/delegations'),
  login: (username: string, password: string, institute_code = '') =>
    req('/auth/login', { method: 'POST', body: JSON.stringify({ username, password, institute_code: institute_code || undefined }) }),
  institutes: () => req('/institutes'),
  instituteWorkspaceOptions: () => req('/institutes/workspace-options'),
  publicInstituteOptions: () => req('/institutes/public-options'),
  switchInstituteWorkspace: (id: string) => req(`/institutes/workspace-options/${id}/switch`, { method: 'POST' }),
  emailNotificationStatus: () => req('/institutes/email-status'),
  retryInstituteEmail: (id: string, employee_id?: string) => req(`/institutes/${id}/retry-email`, { method: 'POST', body: JSON.stringify({ employee_id }) }),
  createInstitute: (body: any) => req('/institutes', { method: 'POST', body: JSON.stringify(body) }),
  openInstituteWorkspace: (id: string) => req(`/institutes/${id}/open-workspace`, { method: 'POST' }),
  retryInstitute: (id: string) => req(`/institutes/${id}/retry`, { method: 'POST' }),
  instituteEmployees: (id: string) => req(`/institutes/${id}/employees`),
  createInstituteEmployee: (id: string, body: any) => req(`/institutes/${id}/employees`, { method: 'POST', body: JSON.stringify(body) }),
  instituteDepartments: (id: string) => req(`/institutes/${id}/departments`),
  facultyOnboardingOptions: () => req('/institutes/faculty-onboarding/options'),
  facultyRegistration: (id: string) => req(`/institutes/faculty-onboarding/${encodeURIComponent(id)}`),
  createFacultyAccount: (body: any) => req('/institutes/faculty-onboarding', { method: 'POST', body: JSON.stringify(body) }),
  createInstituteDepartment: (id: string, body: any) => req(`/institutes/${id}/departments`, { method: 'POST', body: JSON.stringify(body) }),
  updateInstituteDepartment: (id: string, departmentId: string, body: any) => req(`/institutes/${id}/departments/${departmentId}`, { method: 'PUT', body: JSON.stringify(body) }),
  deactivateInstituteDepartment: (id: string, departmentId: string) => req(`/institutes/${id}/departments/${departmentId}`, { method: 'DELETE' }),
  reassignInstituteHod: (id: string, departmentId: string, body: any) => req(`/institutes/${id}/departments/${departmentId}/reassign-hod`, { method: 'POST', body: JSON.stringify(body) }),
  updateInstituteEmployee: (id: string, employeeId: string, body: any) => req(`/institutes/${id}/employees/${encodeURIComponent(employeeId)}`, { method: 'PUT', body: JSON.stringify(body) }),
  deactivateInstituteEmployee: (id: string, employeeId: string) => req(`/institutes/${id}/employees/${encodeURIComponent(employeeId)}`, { method: 'DELETE' }),
  me: () => req('/me'),
  stats: () => req('/stats'),
  catalog: () => req('/catalog'),
  offices: () => req('/directory/offices').then((r: any) => r.offices || r),
  office: (n: number) => req(`/directory/office/${n}`),
  officeDetail: (n: number) => req(`/directory/office/${n}`),
  roles: () => req('/directory/roles'),
  dashboard: () => req('/dashboard'),
  myPermissions: () => req('/authz/my-permissions'),
  authzCheck: (action: string, resource = '*', amount?: number) =>
    req('/authz/check', { method: 'POST', body: JSON.stringify({ action, resource, amount }) }),
  check: (action: string, resource = '*', amount?: number) =>
    req('/authz/check', { method: 'POST', body: JSON.stringify({ action, resource, amount }) }),

  matrix: (kind: string) => req(`/matrices/${kind}`),
  rbacMatrix: () => req('/matrices/rbac'),
  approvalMatrix: () => req('/matrices/approval'),
  scopeMatrix: () => req('/matrices/scope'),

  processes: () => req('/workflows/processes'),
  startWorkflow: (process_key: string, title: string, amount?: number, source_type = '', source_id = '') =>
    req('/workflows/start', { method: 'POST', body: JSON.stringify({ process_key, title, amount, source_type, source_id }) }),
  decideWorkflow: (workflow_id: string, action: string, reason = '', expected_version?: number) =>
    req('/workflows/decide', { method: 'POST', body: JSON.stringify({ workflow_id, action, reason, expected_version }) }),
  createAttendanceCondonation: (body: any) => req('/attendance/condonation', { method: 'POST', body: JSON.stringify(body) }),
  createCondonationInvoice: (body: any) => req('/finance/condonation-invoice', { method: 'POST', body: JSON.stringify(body) }),
  submitSeriousDiscipline: (id: string) => req(`/discipline/${id}/submit`, { method: 'POST' }),
  createPromotion: (body: any) => req('/specialist/hr/promotions', { method: 'POST', body: JSON.stringify(body) }),
  executePromotion: (id: string) => req(`/specialist/hr/promotions/${id}/execute`, { method: 'POST' }),
  issuePurchaseOrder: (requirementId: string) => req(`/specialist/${requirementId}/purchase-order`, { method: 'POST' }),
  escalateCourseRegistration: (enrollmentId: string) => req(`/portal/faculty/course-registrations/${enrollmentId}/escalate`, { method: 'POST' }),
  workflows: (scope = 'all') => req(`/workflows?scope=${scope}`),
  workflow: (id: string) => req(`/workflows/${id}`),
  payrollRuns: () => req('/portal/payroll/runs'),
  paySalary: (entryId: string) => req(`/portal/payroll/entries/${encodeURIComponent(entryId)}/pay`, { method: 'POST' }),
  reconcileSalary: (entryId: string) => req(`/portal/payroll/entries/${encodeURIComponent(entryId)}/reconcile`, { method: 'POST' }),
  createPayrollRun: (body: any) => req('/portal/payroll/runs', { method: 'POST', body: JSON.stringify(body) }),
  payrollRunDetails: (runId: string) => req(`/portal/payroll/runs/${encodeURIComponent(runId)}`),
  updatePayrollEntryStatus: (entryId: string, status: string, reference = '') =>
    req(`/portal/payroll/entries/${encodeURIComponent(entryId)}/status`, { method: 'POST', body: JSON.stringify({ status, reference }) }),
  chairmanApprovals: (params: Record<string, any> = {}) => {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([key, value]) => {
      if (value == null || value === '') return
      qs.set(key, String(value))
    })
    const suffix = qs.toString()
    return req(`/approvals/chairman${suffix ? `?${suffix}` : ''}`)
  },
  chairmanInitiateRequest: (body: any) =>
    req('/approvals/chairman/initiate', { method: 'POST', body: JSON.stringify(body) }),
  chairmanDelegations: (params: Record<string, any> = {}) => {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([key, value]) => {
      if (value == null || value === '') return
      qs.set(key, String(value))
    })
    const suffix = qs.toString()
    return req(`/delegations/chairman${suffix ? `?${suffix}` : ''}`)
  },
  chairmanCreateDelegation: (body: any) =>
    req('/delegations/chairman', { method: 'POST', body: JSON.stringify(body) }),

  delegations: () => req('/delegations'),
  createDelegation: (b: any) => req('/delegations', { method: 'POST', body: JSON.stringify(b) }),
  revokeDelegation: (id: string) => req(`/delegations/${id}/revoke`, { method: 'POST' }),

  notifications: () => req('/notifications'),
  readNotification: (id: string) => req(`/notifications/${id}/read`, { method: 'POST' }),

  audit: (limit = 60) => req(`/audit?limit=${limit}`),
  verifyAudit: () => req('/audit/verify'),
  administrationDashboard: () => req('/administration/dashboard'),
  administrationAlerts: (params: Record<string, string | boolean | number> = {}) => req(`/administration/alerts?${new URLSearchParams(Object.entries(params).map(([k,v]) => [k,String(v)])).toString()}`),
  administrationReport: (type: string, params: Record<string, string | boolean | number> = {}) => req(`/administration/reports/${encodeURIComponent(type)}?${new URLSearchParams(Object.entries(params).map(([k,v]) => [k,String(v)])).toString()}`),
  administrationReportExport: (type: string, params: Record<string, string | boolean | number> = {}) => req(`/administration/reports/${encodeURIComponent(type)}/export.csv?${new URLSearchParams(Object.entries(params).map(([k,v]) => [k,String(v)])).toString()}`),
  administrativePlans: (params: Record<string, string | boolean | number> = {}) => req(`/administrative-plans?${new URLSearchParams(Object.entries(params).map(([k,v]) => [k,String(v)])).toString()}`),
  createAdministrativePlan: (body: any) => req('/administrative-plans', { method: 'POST', body: JSON.stringify(body) }),
  submitAdministrativePlan: (id: string, body: any) => req(`/administrative-plans/${id}/submit`, { method: 'POST', body: JSON.stringify(body) }),
  withdrawAdministrativePlan: (id: string, body: any) => req(`/administrative-plans/${id}/withdraw`, { method: 'POST', body: JSON.stringify(body) }),
  administrativePlan: (id: string) => req(`/administrative-plans/${id}`),
  administrativePlanHistory: (id: string) => req(`/administrative-plans/${id}/history`),
  administrativeRequirements: (params: Record<string, string | boolean> = {}) => req(`/administrative-requirements?${new URLSearchParams(Object.entries(params).map(([k,v]) => [k,String(v)])).toString()}`),
  createAdministrativeRequirement: (body: any) => req('/administrative-requirements', { method: 'POST', body: JSON.stringify(body) }),
  administrativeRequirementAction: (id: string, action: string, body: any) => req(`/administrative-requirements/${id}/${action}`, { method: 'POST', body: JSON.stringify(body) }),
  rejectAdministrativeApproval: (id: string, body: any) => req(`/administrative-requirements/${id}/approve-reject`, { method: 'POST', body: JSON.stringify(body) }),
  administrativeRequirement: (id: string) => req(`/administrative-requirements/${id}`),
  administrativeRequirementEvidence: (id: string) => req(`/administrative-requirements/${id}/evidence`),
  administrativeRequirementEvidencePolicy: (id: string) => req(`/administrative-requirements/${id}/evidence-policy`),
  administrativeRequirementTimeline: (id: string) => req(`/administrative-requirements/${id}/timeline`),
  specialistQueue: () => req('/specialist/queue'),
  specialistDetail: (id: string) => req(`/specialist/${id}`),
  financeDetail: (id: string) => req(`/administrative-requirements/${id}/finance`),
  reserveFinance: (id: string, body: any) => req(`/administrative-requirements/${id}/finance/reserve`, { method: 'POST', body: JSON.stringify(body) }),
  commitFinance: (id: string, body: any) => req(`/administrative-requirements/${id}/finance/commit`, { method: 'POST', body: JSON.stringify(body) }),
  specialistAccept: (id: string, body: any) => req(`/administrative-requirements/${id}/accept`, { method: 'POST', body: JSON.stringify(body) }),
  verifyAdministrativeEvidence: (id: string, body: any) => req(`/administrative-evidence/${id}/verify`, { method: 'POST', body: JSON.stringify(body) }),
  rejectAdministrativeEvidence: (id: string, body: any) => req(`/administrative-evidence/${id}/reject`, { method: 'POST', body: JSON.stringify(body) }),
  createSpecialistRecord: (id: string, body: any = {}) => req(`/specialist/${id}`, { method: 'POST', body: JSON.stringify(body) }),
  updateSpecialistRecord: (id: string, body: any) => req(`/specialist/${id}/update`, { method: 'POST', body: JSON.stringify(body) }),

  // ---- role switching ----
  switchRole: (role: string) =>
    req('/auth/switch-role', { method: 'POST', body: JSON.stringify({ role }) }),

  // ---- workspace / capabilities ----
  workspace: () => req('/workspace'),
  overview: () => req('/overview'),
  principalOverview: (academic_year = '', student_semester = '') => {
    // Defend against a stale cached UI role after login/role switching.  The
    // server remains authoritative, but do not issue a Principal-only request
    // unless the active bearer token itself represents that Principal scope.
    const scopeError = principalCampusTokenError()
    // Return a rejected promise rather than throwing synchronously. React
    // effects can handle this like every other API failure, with no uncaught
    // browser error and no forbidden network request.
    if (scopeError) return Promise.reject(scopeError)
    const params = new URLSearchParams({ academic_year })
    if (student_semester) params.set('student_semester', student_semester)
    return req(`/overview/principal?${params.toString()}`)
  },
  principalAtRiskStudents: () => req('/principal/at-risk-students'),
  principalComplianceRequirements: () => req('/principal/compliance-requirements'),
  principalEscalations: () => req('/principal/escalations'),
  approvalHistory: (filters: Record<string, string> = {}) => req(`/approval-history?${new URLSearchParams(filters).toString()}`),
  escalations: (filters: Record<string, string> = {}) => req(`/escalations?${new URLSearchParams(filters).toString()}`),
  createCampusEscalation: (body: any) => req('/escalations', { method: 'POST', body: JSON.stringify(body) }),
  resubmitCampusEscalation: (id: string, reason: string) => req(`/escalations/${encodeURIComponent(id)}/resubmit`, { method: 'POST', body: JSON.stringify({ reason }) }),
  riskSummary: () => req('/risks/summary'),
  risks: (filters: Record<string, string> = {}) => req(`/risks?${new URLSearchParams(Object.entries(filters).filter(([, value]) => Boolean(value)) as [string, string][]).toString()}`),
  riskOwners: () => req('/risks/owners'),
  risk: (id: string) => req(`/risks/${encodeURIComponent(id)}`),
  createRisk: (body: any) => req('/risks', { method: 'POST', body: JSON.stringify(body) }),
  updateRisk: (id: string, body: any) => req(`/risks/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) }),
  assignRisk: (id: string, owner_id: string) => req(`/risks/${encodeURIComponent(id)}/assign`, { method: 'POST', body: JSON.stringify({ owner_id }) }),
  createRiskAction: (id: string, body: any) => req(`/risks/${encodeURIComponent(id)}/actions`, { method: 'POST', body: JSON.stringify(body) }),
  completeRiskAction: (riskId: string, actionId: string, note: string) => req(`/risks/${encodeURIComponent(riskId)}/actions/${encodeURIComponent(actionId)}/complete`, { method: 'POST', body: JSON.stringify({ reason: note || 'Completed' }) }),
  verifyRiskAction: (riskId: string, actionId: string) => req(`/risks/${encodeURIComponent(riskId)}/actions/${encodeURIComponent(actionId)}/verify`, { method: 'POST' }),
  resolveRisk: (id: string, reason: string, resolution_notes = '') => req(`/risks/${encodeURIComponent(id)}/resolve`, { method: 'POST', body: JSON.stringify({ reason, resolution_notes }) }),
  closeRisk: (id: string, reason: string) => req(`/risks/${encodeURIComponent(id)}/close`, { method: 'POST', body: JSON.stringify({ reason }) }),
  escalateRisk: (id: string, reason: string) => req(`/risks/${encodeURIComponent(id)}/escalate`, { method: 'POST', body: JSON.stringify({ reason }) }),
  bop: () => req('/bop'),
  createBop: (body: any) => req('/bop', { method: 'POST', body: JSON.stringify(body) }),
  updateBop: (id: string, body: any) => req(`/bop/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(body) }),
  submitBop: (id: string) => req(`/bop/${encodeURIComponent(id)}/submit`, { method: 'POST' }),
  resubmitBop: (id: string) => req(`/bop/${encodeURIComponent(id)}/resubmit`, { method: 'POST' }),
  campusReports: () => req('/campus-reports'),
  createCampusReport: (body: any) => req('/campus-reports', { method: 'POST', body: JSON.stringify(body) }),
  updateCampusReport: (id: string, body: any) => req(`/campus-reports/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) }),
  submitCampusReport: (id: string) => req(`/campus-reports/${encodeURIComponent(id)}/submit`, { method: 'POST' }),
  viceChairmanCampusReports: (status = '') => req(`/vice-chairman/campus-reports${status ? `?status=${encodeURIComponent(status)}` : ''}`),
  decideCampusReport: (id: string, body: any) => req(`/vice-chairman/campus-reports/${encodeURIComponent(id)}/decision`, { method: 'POST', body: JSON.stringify(body) }),
  complianceRequirements: (filters: Record<string, string> = {}) => req(`/compliance-requirements?${new URLSearchParams(filters).toString()}`),
  complianceRequirement: (id: string) => req(`/compliance-requirements/${encodeURIComponent(id)}`),
  examSectionOversight: (sectionId: string) => req(`/exams/sections/${encodeURIComponent(sectionId)}/oversight`),
  chairmanOverview: (start = '', end = '') => {
    const params = new URLSearchParams()
    if (start) params.set('start', start)
    if (end) params.set('end', end)
    const qs = params.toString()
    return req(`/overview/chairman${qs ? `?${qs}` : ''}`)
  },
  chairmanOutstandingFees: (start = '') => {
    const params = new URLSearchParams()
    if (start) params.set('start', start)
    const qs = params.toString()
    return req(`/overview/chairman/outstanding-fees${qs ? `?${qs}` : ''}`)
  },
  calendar: (start = '') => {
    const params = new URLSearchParams()
    if (start) params.set('start', start)
    const qs = params.toString()
    return req(`/calendar${qs ? `?${qs}` : ''}`)
  },
  createCalendarEvent: (body: any) => req('/calendar', { method: 'POST', body: JSON.stringify(body) }),
  updateCalendarEvent: (id: string, body: any) => req(`/calendar/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  deleteCalendarEvent: (id: string) => req(`/calendar/${id}`, { method: 'DELETE' }),
  academicCalendar: (term = '', filters: any = {}, fresh = false) => {
    const params = new URLSearchParams()
    if (term) params.set('term', term)
    if (filters.academicYear) params.set('academic_year', filters.academicYear)
    if (filters.programId) params.set('program_id', filters.programId)
    if (filters.departmentId) params.set('department_id', filters.departmentId)
    if (filters.studentYear) params.set('student_year', String(filters.studentYear))
    // Calendar workflow screens are shared across different users.  A fresh
    // read is required after a coordinator submits an item for review.
    if (fresh) params.set('_refresh', String(Date.now()))
    const qs = params.toString()
    return req(`/academic-calendar${qs ? `?${qs}` : ''}`)
  },
  academicCalendarReviewQueue: () => req(`/academic-calendar/review-queue?_refresh=${Date.now()}`),
  deanDashboard: (filters: Record<string, string | number> = {}) => {
    const params = new URLSearchParams()
    Object.entries(filters).forEach(([key, value]) => {
      if (value !== '' && value != null) params.set(key, String(value))
    })
    const qs = params.toString()
    return req(`/academics/dean-dashboard${qs ? `?${qs}` : ''}`)
  },
  createAcademicCalendarEntry: (body: any) =>
    req('/academic-calendar', { method: 'POST', body: JSON.stringify(body) }),
  updateAcademicCalendarEntry: (id: string, body: any) =>
    req(`/academic-calendar/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  deleteAcademicCalendarEntry: (id: string) => req(`/academic-calendar/${id}`, { method: 'DELETE' }),
  submitAcademicCalendarEntry: (id: string) => req(`/academic-calendar/${id}/submit`, { method: 'POST' }),
  decideAcademicCalendarEntry: (id: string, body: any) => req(`/academic-calendar/${id}/decision`, { method: 'POST', body: JSON.stringify(body) }),
  publishAcademicCalendarEntry: (id: string) => req(`/academic-calendar/${id}/publish`, { method: 'POST' }),
  registrationSections: () => req('/student/registration/sections'),
  enrollInSection: (id: string) => req(`/student/registration/sections/${id}/enroll`, { method: 'POST' }),
  createAcademicCalendarProposal: (body: any) => req('/academic-calendar/proposals', { method: 'POST', body: JSON.stringify(body) }),
  submitAcademicCalendarProposal: (id: string, expected_status_version: number) => req(`/academic-calendar/proposals/${id}/submit`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  decideAcademicCalendarProposal: (id: string, decision: string, expected_status_version: number, reason = '') => req(`/academic-calendar/proposals/${id}/decision/${decision}`, { method: 'POST', body: JSON.stringify({ expected_status_version, reason }) }),
  curriculumProposals: () => req('/curriculum/proposals'),
  createCurriculumProposal: (body: any) => req('/curriculum/proposals', { method: 'POST', body: JSON.stringify(body) }),
  submitCurriculumProposal: (id: string, expected_status_version: number) => req(`/curriculum/proposals/${id}/submit`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  decideCurriculumProposal: (id: string, decision: string, expected_status_version: number, reason = '') => req(`/curriculum/proposals/${id}/decision/${decision}`, { method: 'POST', body: JSON.stringify({ expected_status_version, reason }) }),
  programProposals: () => requestJson('/programs/proposals', { cache: 'no-store' }),
  createProgramProposal: (body: any) => req('/programs/proposals', { method: 'POST', body: JSON.stringify(body) }),
  submitProgramProposal: (id: string, expected_status_version: number) => req(`/programs/proposals/${id}/submit`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  decideProgramProposal: (id: string, decision: string, expected_status_version: number, reason = '') => req(`/programs/proposals/${id}/decision/${decision}`, { method: 'POST', body: JSON.stringify({ expected_status_version, reason }) }),
  studentSections: () => requestJson('/academics/student-sections', { cache: 'no-store' }),
  studentSection: (id: string) => requestJson(`/academics/student-sections/${id}`, { cache: 'no-store' }),
  createStudentSection: (body: any) => req('/academics/student-sections', { method: 'POST', body: JSON.stringify(body) }),
  correctStudentSectionContext: (id: string, body: any) => req(`/academics/student-sections/${id}/context`, { method: 'PATCH', body: JSON.stringify(body) }),
  addStudentSectionSubjects: (id: string, offering_ids: string[]) => req(`/academics/student-sections/${id}/subjects`, { method: 'POST', body: JSON.stringify({ offering_ids }) }),
  addStudentSectionMembers: (id: string, student_ids: string[]) => req(`/academics/student-sections/${id}/members`, { method: 'POST', body: JSON.stringify({ student_ids }) }),
  allocationProposals: () => req('/academics/allocation/proposals'),
  createAllocationProposal: (body: any) => req('/academics/allocation/proposals', { method: 'POST', body: JSON.stringify(body) }),
  submitAllocationProposal: (id: string, expected_status_version: number) => req(`/academics/allocation/proposals/${id}/submit`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  decideAllocationProposal: (id: string, decision: string, expected_status_version: number, reason = '') => req(`/academics/allocation/proposals/${id}/decision/${decision}`, { method: 'POST', body: JSON.stringify({ expected_status_version, reason }) }),
  timetableReadiness: () => req('/academics/timetable/readiness'),
  academicQualityRisks: () => req('/academics/quality/risks'),
  campusHeadRisks: () => req('/campus/risks'),
  campusLeadership: () => req('/campus-leadership'),
  qualityReviews: () => req('/academics/quality/reviews'),
  qualityEffectiveness: (id: string) => req(`/academics/quality/reviews/${id}/effectiveness`),
  createQualityReview: (body: any) => req('/academics/quality/reviews', { method: 'POST', body: JSON.stringify(body) }),
  createCorrectiveAction: (reviewId: string, body: any) => req(`/academics/quality/reviews/${reviewId}/actions`, { method: 'POST', body: JSON.stringify(body) }),
  correctiveActions: () => req('/academics/quality/actions'),
  submitCorrectiveAction: (id: string, body: any) => req(`/academics/quality/actions/${id}/submit`, { method: 'POST', body: JSON.stringify(body) }),
  verifyCorrectiveAction: (id: string, body: any) => req(`/academics/quality/actions/${id}/verify`, { method: 'POST', body: JSON.stringify(body) }),
  committees: () => req('/academics/committees'),
  createCommittee: (body: any) => req('/academics/committees', { method: 'POST', body: JSON.stringify(body) }),
  updateCommittee: (id: string, body: any) => req(`/academics/committees/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  createCommitteeMeeting: (body: any) => req('/academics/committees/meetings', { method: 'POST', body: JSON.stringify(body) }),
  createCommitteeResolution: (id: string, body: any) => req(`/academics/committees/meetings/${id}/resolutions`, { method: 'POST', body: JSON.stringify(body) }),
  addCommitteeMember: (id: string, body: any) => req(`/academics/committees/${id}/members`, { method: 'POST', body: JSON.stringify(body) }),
  committeeMembers: (id: string) => req(`/academics/committees/${id}/members`),
  removeCommitteeMember: (committeeId: string, memberId: string) => req(`/academics/committees/${committeeId}/members/${memberId}`, { method: 'DELETE' }),
  committeeMeetings: (id: string) => req(`/academics/committees/${id}/meetings`),
  committeeResolutions: (id: string) => req(`/academics/committees/${id}/resolutions`),
  committeeActionItems: () => req('/academics/committees/action-items'),
  transitionMeeting: (id: string, body: any) => req(`/academics/committees/meetings/${id}/transition`, { method: 'POST', body: JSON.stringify(body) }),
  transitionResolution: (id: string, body: any) => req(`/academics/committees/resolutions/${id}/transition`, { method: 'POST', body: JSON.stringify(body) }),
  verifyCommitteeAction: (id: string, body: any) => req(`/academics/committees/action-items/${id}/verify`, { method: 'POST', body: JSON.stringify(body) }),
  outcomes: (programId = '', courseId = '') => req(`/academics/outcomes?program_id=${programId}&course_id=${courseId}`),
  addProgramOutcome: (body: any) => req('/academics/outcomes/program', { method: 'POST', body: JSON.stringify(body) }),
  addCourseOutcome: (body: any) => req('/academics/outcomes/course', { method: 'POST', body: JSON.stringify(body) }),
  mapOutcomes: (body: any) => req('/academics/outcomes/map', { method: 'POST', body: JSON.stringify(body) }),
  attainment: (programId = '', courseId = '') => req(`/academics/attainment?program_id=${programId}&course_id=${courseId}`),
  attainmentAlerts: (programId = '', courseId = '') => req(`/academics/attainment/alerts?program_id=${programId}&course_id=${courseId}`),
  attainmentAggregate: (level = 'course', term = '') => req(`/academics/attainment/aggregate?level=${encodeURIComponent(level)}&term=${encodeURIComponent(term)}`),
  attainmentValidation: (term = '') => req(`/academics/attainment/validation?term=${encodeURIComponent(term)}`),
  linkAttainmentAlerts: () => req('/academics/attainment/alerts/link-quality-reviews', { method: 'POST' }),
  nextSemesterPlans: () => req('/academics/next-semester-plans'),
  compareNextSemesterPlans: (source: string, target: string) => req(`/academics/next-semester-plans/compare?source_term=${encodeURIComponent(source)}&target_term=${encodeURIComponent(target)}`),
  enqueueJob: (body: any) => req('/jobs', { method: 'POST', body: JSON.stringify(body) }),
  monitorJobs: () => req('/jobs'),
  academicReport: (type: string, format = 'csv') => downloadAcademicReport(type, format),
  createNextSemesterPlan: (body: any) => req('/academics/next-semester-plans', { method: 'POST', body: JSON.stringify(body) }),
  transitionQualityReview: (id: string, body: any) => req(`/academics/quality/reviews/${id}/transition`, { method: 'POST', body: JSON.stringify(body) }),
  recordQualityEffectiveness: (id: string, body: any) => req(`/academics/quality/reviews/${id}/effectiveness`, { method: 'POST', body: JSON.stringify(body) }),
  transitionNextSemesterPlan: (id: string, body: any) => req(`/academics/next-semester-plans/${id}/transition`, { method: 'POST', body: JSON.stringify(body) }),
  resolveTimetableException: (id: string) => req(`/academics/timetable/readiness/${id}/resolve`, { method: 'POST' }),
  createTimetableChange: (body: any) => req('/academics/timetable-changes', { method: 'POST', body: JSON.stringify(body) }),
  timetableChanges: () => req('/academics/timetable-changes'),
  transitionTimetableChange: (id: string, action: string, expected_version?: number, reason = '', expected_workflow_version?: number) => req(`/academics/timetable-changes/${id}/${action}`, { method: 'POST', body: JSON.stringify({ expected_version, reason, expected_workflow_version }) }),
  governancePolicies: () => req('/academic-governance/policies'),
  governanceInbox: (state = '') => req(`/academic-governance/inbox${state ? `?state=${encodeURIComponent(state)}` : ''}`),
  governanceTransition: (id: string, body: any) => req(`/academic-governance/proposals/${id}/transition`, { method: 'POST', body: JSON.stringify(body) }),
  myRequests: () => req('/academic-governance/my-requests'),
  transitionMyRequest: (id: string, body: any) => req(`/academic-governance/my-requests/${id}/transition`, { method: 'POST', body: JSON.stringify(body) }),
  governanceAssignReviewer: (id: string, body: any) => req(`/academic-governance/proposals/${id}/reviewer`, { method: 'POST', body: JSON.stringify(body) }),
  governanceDocuments: (type: string, id: string) => req(`/academic-governance/documents/${type}/${id}`),
  governanceUploadDocument: (body: any) => req('/academic-governance/documents', { method: 'POST', body: JSON.stringify(body) }),
  governanceNotificationOutcomes: () => req('/academic-governance/notifications/outcomes'),
  governanceRecords: (type: string, ref: string) => req(`/academic-governance/records/${type}/${ref}`),
  governanceExceptions: () => req('/academic-governance/exceptions'),
  governanceExceptionTransition: (id: string, body: any) => req(`/academic-governance/exceptions/${id}/transition`, { method: 'POST', body: JSON.stringify(body) }),
  curriculumVersions: () => req('/academic-governance/curriculum/versions'),
  createCurriculumVersion: (body: any) => req('/academic-governance/curriculum/versions', { method: 'POST', body: JSON.stringify(body) }),
  publishSuperadminCurriculum: (body: any) => req('/academic-governance/curriculum/versions/superadmin-publish', { method: 'POST', body: JSON.stringify(body) }),
  compareCurriculumVersions: (id: string, otherId: string) => req(`/academic-governance/curriculum/versions/${id}/compare/${otherId}`),
  publishCurriculumVersion: (id: string) => req(`/academic-governance/curriculum/versions/${id}/publish`, { method: 'POST' }),
  calendarVersions: () => req('/academic-governance/calendar/versions'),
  createCalendarVersion: (body: any) => req('/academic-governance/calendar/versions', { method: 'POST', body: JSON.stringify(body) }),
  publishCalendarVersion: (id: string) => req(`/academic-governance/calendar/versions/${id}/publish`, { method: 'POST' }),
  acknowledgeCalendarImpact: (id: string, downstream: string, reason = '') => req(`/academic-governance/calendar/versions/${id}/acknowledge/${encodeURIComponent(downstream)}?reason=${encodeURIComponent(reason)}`, { method: 'POST' }),
  assessProgram: (body: any) => req('/academic-governance/program/assessments', { method: 'POST', body: JSON.stringify(body) }),
  programAssessment: (proposalId: string) => req(`/academic-governance/program/assessments/${proposalId}`),
  setFacultyAvailability: (body: any) => req('/academic-governance/faculty/availability', { method: 'POST', body: JSON.stringify(body) }),
  setWorkloadRule: (body: any) => req('/academic-governance/faculty/workload-rules', { method: 'POST', body: JSON.stringify(body) }),
  facultyWorkload: (term = '') => req(`/academic-governance/faculty/workload${term ? `/${encodeURIComponent(term)}` : ''}`),
  facultyConflicts: () => req('/academic-governance/faculty/conflicts'),
  createFacultyConflict: (body: any) => req('/academic-governance/faculty/conflicts', { method: 'POST', body: JSON.stringify(body) }),
  approveFacultyConflict: (id: string, reason = '') => req(`/academic-governance/faculty/conflicts/${id}/approve?reason=${encodeURIComponent(reason)}`, { method: 'POST' }),
  timetableConflicts: (term = '') => req(`/academic-governance/timetable/conflicts${term ? `?term=${encodeURIComponent(term)}` : ''}`),
  createTeachingPlan: (body: any) => req('/academic-governance/delivery/plans', { method: 'POST', body: JSON.stringify(body) }),
  addSyllabusProgress: (id: string, body: any) => req(`/academic-governance/delivery/plans/${id}/progress`, { method: 'POST', body: JSON.stringify(body) }),
  createAcademicMilestone: (body: any) => req('/academic-governance/delivery/milestones', { method: 'POST', body: JSON.stringify(body) }),
  updateCourseCompletion: (body: any) => req('/academic-governance/delivery/completions', { method: 'POST', body: JSON.stringify(body) }),
  createDeliveryException: (body: any) => req('/academic-governance/delivery/exceptions', { method: 'POST', body: JSON.stringify(body) }),
  deliveryMonitoring: (term = '') => req(`/academic-governance/delivery/monitoring${term ? `?term=${encodeURIComponent(term)}` : ''}`),

  // ---- students ----
  students: (q = '', dept = '', page = 1, pageSize = 25, filters: any = {}) => {
    const params = new URLSearchParams({ q, dept, page: String(page), page_size: String(pageSize) })
    if (filters.program) params.set('program', filters.program)
    if (filters.academicYear) params.set('academic_year', filters.academicYear)
    if (filters.studyYear) params.set('study_year', String(filters.studyYear))
    if (filters.semester) params.set('semester', String(filters.semester))
    if (filters.section) params.set('section', filters.section)
    if (filters.risk) params.set('risk', filters.risk)
    return req(`/students?${params.toString()}`)
  },
  studentDashboardSummary: () => req('/students/dashboard-summary'),
  studentProfile: (id: string) => req(`/students/${encodeURIComponent(id)}/profile`),
  facultyStaff: (q = '', dept = '', kind = '', page = 1, filters: any = {}) => req(`/faculty-staff?q=${encodeURIComponent(q)}&dept=${encodeURIComponent(dept)}&kind=${encodeURIComponent(kind)}&page=${page}&designation=${encodeURIComponent(filters.designation || '')}&status=${encodeURIComponent(filters.status || '')}`),
  facultyProfile: (id: string) => req(`/faculty-staff/${encodeURIComponent(id)}`),
  addStudent: (b: any) => req('/students', { method: 'POST', body: JSON.stringify(b) }),

  // ---- academics ----
  academicDepartments: () => req('/academics/departments'),
  createAcademicDepartment: (body: any) => req('/academics/departments', { method: 'POST', body: JSON.stringify(body) }),
  updateAcademicDepartment: (id: string, body: any) => req(`/academics/departments/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(body) }),
  archiveAcademicDepartment: (id: string, body: any) => req(`/academics/departments/${encodeURIComponent(id)}`, { method: 'DELETE', body: JSON.stringify(body) }),
  academicProgrammes: () => req('/academics/programmes'),
  createAcademicProgramme: (body: any) => req('/academics/programmes', { method: 'POST', body: JSON.stringify(body) }),
  courses: () => req('/academics/courses'),
  academicPrograms: () => req('/academics/programs'),
  courseOfferings: () => req('/academics/course-offerings'),
  courseOfferingsSummary: () => req('/academics/course-offerings-summary'),
  createCourseOffering: (b: any) => req('/academics/course-offerings', { method: 'POST', body: JSON.stringify(b) }),
  deleteCourseOffering: (id: string) => req(`/academics/course-offerings/${id}`, { method: 'DELETE' }),
  deleteAcademicProgramme: (id: string) => req(`/academics/programmes/${id}`, { method: 'DELETE' }),
  deleteAcademicCourse: (id: string) => req(`/academics/courses/${id}`, { method: 'DELETE' }),
  deleteAcademicSection: (id: string) => req(`/academics/sections/${id}`, { method: 'DELETE' }),
  updateCourseOffering: (id: string, b: any) => req(`/academics/course-offerings/${id}`, { method: 'PUT', body: JSON.stringify(b) }),
  changeCourseOfferingStatus: (id: string, status: string) => req(`/academics/course-offerings/${id}/status`, { method: 'POST', body: JSON.stringify({ status }) }),
  saveHodInput: (id: string, body: any) => req(`/academics/course-offerings/${id}/hod-input`, { method: 'PUT', body: JSON.stringify(body) }),
  submitHodInput: (id: string) => req(`/academics/course-offerings/${id}/hod-input/submit`, { method: 'POST' }),
  facultyAllocations: (id: string) => req(`/academics/course-offerings/${id}/faculty-allocations`),
  superadminOfferingFaculty: (id: string) => req(`/academics/course-offerings/${id}/superadmin-faculty`),
  superadminAssignFaculty: (id: string, body: any) => req(`/academics/course-offerings/${id}/superadmin-faculty`, { method: 'POST', body: JSON.stringify(body) }),
  createFacultyAllocation: (id: string, body: any) => req(`/academics/course-offerings/${id}/faculty-allocations`, { method: 'POST', body: JSON.stringify(body) }),
  updateFacultyAllocation: (offeringId: string, allocationId: string, body: any) => req(`/academics/course-offerings/${offeringId}/faculty-allocations/${allocationId}`, { method: 'PUT', body: JSON.stringify(body) }),
  hodInput: (id: string) => req(`/academics/course-offerings/${id}/hod-input`),
  courseOfferingReadiness: (id: string) => req(`/academics/course-offerings/${id}/readiness`),
  curriculumExecution: (filters: any = {}) => { const q = new URLSearchParams(); Object.entries(filters).forEach(([k, v]) => { if (v !== '' && v !== undefined && v !== null) q.set(k, String(v)); }); const qs = q.toString(); return req(`/academics/curriculum-execution${qs ? `?${qs}` : ''}`); },
  updateCurriculumExecution: (id: string, body: any) => req(`/academics/curriculum-execution/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  curriculumExecutionIssue: (body: any) => req('/academics/curriculum-execution/issues', { method: 'POST', body: JSON.stringify(body) }),
  updateCurriculumExecutionIssue: (id: string, body: any) => req(`/academics/curriculum-execution/issues/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  createCourse: (b: any) => req('/academics/courses', { method: 'POST', body: JSON.stringify(b) }),
  sections: (page: { limit?: number; offset?: number; includeTimetable?: boolean } = {}) => {
    const params = new URLSearchParams()
    if (page.limit != null) params.set('limit', String(page.limit))
    if (page.offset != null) params.set('offset', String(page.offset))
    if (page.includeTimetable) params.set('include_timetable', 'true')
    const qs = params.toString()
    return req(`/academics/sections${qs ? `?${qs}` : ''}`)
  },
  createSection: (b: any) => req('/academics/sections', { method: 'POST', body: JSON.stringify(b) }),
  teachingAllocations: (facultyId = '') =>
    req(`/academics/teaching-allocations${facultyId ? `?faculty_id=${encodeURIComponent(facultyId)}` : ''}`),
  teachingAllocationCandidates: () => req('/academics/teaching-allocation-candidates'),
  createTeachingAllocation: (b: any) => req('/academics/teaching-allocations', { method: 'POST', body: JSON.stringify(b) }),
  updateTeachingAllocation: (id: string, b: any) => req(`/academics/teaching-allocations/${id}`, { method: 'PUT', body: JSON.stringify(b) }),
  activateTeachingAllocation: (id: string) => req(`/academics/teaching-allocations/${id}/activate`, { method: 'POST' }),
  endTeachingAllocation: (id: string) => req(`/academics/teaching-allocations/${id}/end`, { method: 'POST' }),
  sectionTimetable: (sectionId: string) => req(`/academics/section/${sectionId}/timetable`),
  createTimetableEntry: (sectionId: string, b: any) =>
    req(`/academics/section/${sectionId}/timetable`, { method: 'POST', body: JSON.stringify(b) }),
  updateTimetableEntry: (entryId: string, b: any) =>
    req(`/academics/timetable/${entryId}`, { method: 'PUT', body: JSON.stringify(b) }),
  deactivateTimetableEntry: (entryId: string) => req(`/academics/timetable/${entryId}/deactivate`, { method: 'POST' }),
  timetablePlans: () => req('/academics/timetable-plans'),
  submitTimetablePlan: (body: any) => req('/academics/timetable-plans/submit', { method: 'POST', body: JSON.stringify(body) }),
  timetableHodDecision: (id: string, action: string, reason = '', expected_version?: number) => req(`/academics/timetable-plans/${id}/hod-decision`, { method: 'POST', body: JSON.stringify({ action, reason, expected_version }) }),
  timetableDeanDecision: (id: string, action: string, reason = '', expected_version?: number) => req(`/academics/timetable-plans/${id}/dean-decision`, { method: 'POST', body: JSON.stringify({ action, reason, expected_version }) }),
  timetableVpDecision: (id: string, action: string, reason = '', expected_version?: number) => req(`/academics/timetable-plans/${id}/vp-decision`, { method: 'POST', body: JSON.stringify({ action, reason, expected_version }) }),
  publishTimetablePlan: (id: string) => req(`/academics/timetable-plans/${id}/publish`, { method: 'POST' }),
  closeTimetablePlan: (id: string) => req(`/academics/timetable-plans/${id}/close`, { method: 'POST' }),
  classSessions: () => req('/academics/class-sessions'),
  classSession: (id: string) => req(`/academics/class-sessions/${id}`),
  generateClassSession: (body: any) => req('/academics/class-sessions/generate', { method: 'POST', body: JSON.stringify(body) }),
  transitionClassSession: (id: string, status: string) => req(`/academics/class-sessions/${id}/transition`, { method: 'POST', body: JSON.stringify({ status }) }),
  completeClassSession: (id: string) => req(`/portal/faculty/class-sessions/${id}/complete`, { method: 'POST' }),
  academicConflicts: (filters: any = {}) => {
    const params = new URLSearchParams()
    Object.entries(filters).forEach(([key, value]) => { if (value !== '' && value !== undefined && value !== null) params.set(key, String(value)) })
    const qs = params.toString()
    return req(`/academics/conflicts${qs ? `?${qs}` : ''}`)
  },
  resolveAcademicConflict: (id: string, note: string) => req(`/academics/conflicts/${id}/resolve`, { method: 'POST', body: JSON.stringify({ note }) }),
  sectionAssignments: (sectionId: string) => req(`/academics/section/${sectionId}/assignments`),
  createAssignment: (sectionId: string, b: any) =>
    req(`/academics/section/${sectionId}/assignments`, { method: 'POST', body: JSON.stringify(b) }),
  updateAssignment: (assignmentId: string, b: any) =>
    req(`/academics/assignments/${assignmentId}`, { method: 'PUT', body: JSON.stringify(b) }),
  facultyAssignments: () => req('/faculty/assignments'),
  createFacultyAssignment: (body: any) => req('/faculty/assignments', { method: 'POST', body: JSON.stringify(body) }),
  updateFacultyAssignment: (id: string, body: any) => req(`/faculty/assignments/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  facultyAssignmentSubmissions: (id: string) => req(`/faculty/assignments/${id}/submissions`),
  evaluateAssignmentSubmission: (id: string, body: any) => req(`/faculty/assignment-submissions/${id}/evaluate`, { method: 'POST', body: JSON.stringify(body) }),
  publishAnnouncement: (b: any) => req('/academics/announcements', { method: 'POST', body: JSON.stringify(b) }),
  academicAnnouncements: () => req('/academics/announcements'),
  deleteAnnouncement: (id: string) => req(`/academics/announcements/${id}`, { method: 'DELETE' }),
  messagesWorkspace: () => req('/messages'),
  sendMessage: (body: any) => req('/messages', { method: 'POST', body: JSON.stringify(body) }),
  deleteMessage: (id: string) => req(`/messages/${id}`, { method: 'DELETE' }),

  // ---- attendance ----
  attendanceSections: () => req('/attendance/sections'),
  attendanceRoster: (sid: string, classSessionId = '') => req(`/attendance/roster/${sid}${classSessionId ? `?class_session_id=${encodeURIComponent(classSessionId)}` : ''}`),
  markAttendance: (b: any) => req('/attendance/mark', { method: 'POST', body: JSON.stringify(b) }),
  createAttendanceCorrection: (b: any) => req('/attendance/corrections', { method: 'POST', body: JSON.stringify(b) }),
  attendanceCorrections: (scope = 'mine') => req(`/attendance/corrections?scope=${encodeURIComponent(scope)}`),
  updateAttendanceCorrection: (id: string, b: any) => req(`/attendance/corrections/${id}`, { method: 'PUT', body: JSON.stringify(b) }),
  resubmitAttendanceCorrection: (id: string) => req(`/attendance/corrections/${id}/resubmit`, { method: 'POST' }),
  decideAttendanceCorrection: (id: string, b: any) => req(`/attendance/corrections/${id}/decide`, { method: 'POST', body: JSON.stringify(b) }),
  facultyClassSessions: (onDate = '') => req(`/faculty/class-sessions${onDate ? `?on_date=${encodeURIComponent(onDate)}` : ''}`),
  checkInClassSession: (id: string) => req(`/faculty/class-sessions/${id}/check-in`, { method: 'POST' }),
  finalizeClassSessionAttendance: (id: string) => req(`/faculty/class-sessions/${id}/finalize-attendance`, { method: 'POST' }),

  // ---- exams ----
  examSections: () => req('/exams/sections'),
  examAssessments: (sid: string) => req(`/exams/assessments/${sid}`),
  examTimetable: (sectionId: string) => req(`/exams/timetable/${sectionId}`),
  createAssessment: (b: any) => req('/exams/assessments', { method: 'POST', body: JSON.stringify(b) }),
  updateAssessment: (assessmentId: string, b: any) =>
    req(`/exams/assessments/${assessmentId}`, { method: 'PUT', body: JSON.stringify(b) }),
  createExamTimetable: (b: any) => req('/exams/timetable', { method: 'POST', body: JSON.stringify(b) }),
  updateExamTimetable: (scheduleId: string, b: any) =>
    req(`/exams/timetable/${scheduleId}`, { method: 'PUT', body: JSON.stringify(b) }),
  enterMarks: (b: any) => req('/exams/marks', { method: 'POST', body: JSON.stringify(b) }),
  submitMarksForReview: (assessment_id: string) => req('/exams/marks/submit', { method: 'POST', body: JSON.stringify({ assessment_id }) }),
  marksSubmissions: (scope = 'mine') => req(`/exams/marks/submissions?scope=${encodeURIComponent(scope)}`),
  decideMarksSubmission: (assessmentId: string, body: any) => req(`/exams/marks/submissions/${assessmentId}/decide`, { method: 'POST', body: JSON.stringify(body) }),
  publishMarks: (assessment_id: string) => req('/exams/marks/publish', { method: 'POST', body: JSON.stringify({ assessment_id }) }),
  publishResult: (section_id: string) => req('/exams/publish', { method: 'POST', body: JSON.stringify({ section_id }) }),

  // ---- admissions ----
  applications: () => req('/admissions'),
  decideApplication: (application_id: string, action: string) =>
    req('/admissions/decide', { method: 'POST', body: JSON.stringify({ application_id, action }) }),
  admissionAction: (id: string, action: string, expected_status_version: number, reason = '') =>
    req(`/admissions/${id}/actions`, { method: 'POST', body: JSON.stringify({ action, expected_status_version, reason }) }),
  admissionCorrections: (status = '') => req(`/admissions/corrections${status ? `?status=${encodeURIComponent(status)}` : ''}`),
  downloadAdmissionsReport: () => download('/admissions/reports.pdf', 'ICMS-admissions-report.pdf'),
  openAdmissionDocument: async (applicationId: string, documentId: string) => {
    const viewer = window.open('', '_blank')
    if (!viewer) throw new Error('Allow pop-ups to view the document.')
    const headers: Record<string, string> = {}
    const t = tok()
    if (t) headers.Authorization = `Bearer ${t}`
    const res = await fetch(`${BASE}/admissions/${applicationId}/documents/${documentId}/content`, { headers })
    if (!res.ok) {
      viewer.close()
      const data = await res.json().catch(() => ({}))
      throw new Error(data.detail || 'Could not open the document.')
    }
    const url = URL.createObjectURL(await res.blob())
    viewer.location.href = url
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
  },
  fetchAdmissionDocument: async (applicationId: string, documentId: string) => {
    const headers: Record<string, string> = {}
    const t = tok()
    if (t) headers.Authorization = `Bearer ${t}`
    const res = await fetch(`${BASE}/admissions/${applicationId}/documents/${documentId}/content`, { headers })
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(data.detail || 'Could not load the document.')
    }
    return { url: URL.createObjectURL(await res.blob()), mimeType: res.headers.get('content-type') || '' }
  },
  admissionCycles: () => req('/admissions/cycles'),
  admissionProgrammes: () => req('/admissions/programmes'),
  admissionProgramIntake: () => req('/admissions/program-intake'),
  admissionDocumentStatus: () => req('/admissions/document-status'),
  admissionPhase5Status: () => req('/admissions/phase5-status'),
  admissionFinalApprovals: () => req('/admissions/final-approvals'),
  admissionDirectorMonitoring: () => req('/admissions/director-monitoring'),
  admissionReviewQueue: (params: Record<string, string> = {}) => req(`/admissions/review-queue?${new URLSearchParams(params)}`),
  admissionDetail: (id: string) => req(`/admissions/${id}/detail`),
  createAdmissionCycle: (body: any) => req('/admissions/cycles', { method: 'POST', body: JSON.stringify(body) }),
  updateAdmissionCycle: (id: string, body: any) => req(`/admissions/cycles/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  publishAdmissionCycle: (id: string) => req(`/admissions/cycles/${id}/publish`, { method: 'POST' }),
  closeAdmissionCycle: (id: string) => req(`/admissions/cycles/${id}/close`, { method: 'POST' }),
  bindAdmissionProgram: (cycleId: string, body: any) => req(`/admissions/cycles/${cycleId}/programs`, { method: 'POST', body: JSON.stringify(body) }),
  removeAdmissionProgram: (cycleId: string, cycleProgramId: string) => req(`/admissions/cycles/${cycleId}/programs/${cycleProgramId}`, { method: 'DELETE' }),
  openAdmissionPrograms: () => req('/admissions/open-programs'),
  startApplicantApplication: (body: any) => req('/admissions/applicant/start', { method: 'POST', body: JSON.stringify(body) }),
  superadminStartApplicantApplication: (body: any) => req('/admissions/superadmin/start-application', { method: 'POST', body: JSON.stringify(body) }),
  applicantSession: () => req('/admissions/applicant/session', { method: 'POST' }),
  recoverApplicantAccess: (body: any) => req('/admissions/applicant/access', { method: 'POST', body: JSON.stringify(body) }),
  applicantApplication: (id: string, token: string) => req(`/admissions/applicant/${id}`, { headers: { 'X-Applicant-Access-Token': token } }),
  saveApplicantProfile: (id: string, token: string, body: any) => req(`/admissions/applicant/${id}/profile`, { method: 'PUT', headers: { 'X-Applicant-Access-Token': token }, body: JSON.stringify(body) }),
  saveApplicantJoiningPreferences: (id: string, token: string, body: any) => req(`/admissions/applicant/${id}/joining-preferences`, { method: 'PUT', headers: { 'X-Applicant-Access-Token': token }, body: JSON.stringify(body) }),
  applicantRequirements: (id: string, token: string) => req(`/admissions/applicant/${id}/document-requirements`, { headers: { 'X-Applicant-Access-Token': token } }),
  addApplicantPreference: (id: string, token: string, body: any) => req(`/admissions/applicant/${id}/preferences`, { method: 'POST', headers: { 'X-Applicant-Access-Token': token }, body: JSON.stringify(body) }),
  reorderApplicantPreferences: (id: string, token: string, body: any) => req(`/admissions/applicant/${id}/preferences/order`, { method: 'PUT', headers: { 'X-Applicant-Access-Token': token }, body: JSON.stringify(body) }),
  removeApplicantPreference: (id: string, preferenceId: string, token: string, version: number) => req(`/admissions/applicant/${id}/preferences/${preferenceId}?expected_status_version=${version}`, { method: 'DELETE', headers: { 'X-Applicant-Access-Token': token } }),
  addApplicantDocument: (id: string, token: string, body: any) => req(`/admissions/applicant/${id}/documents`, { method: 'POST', headers: { 'X-Applicant-Access-Token': token }, body: JSON.stringify(body) }),
  submitApplicantApplication: (id: string, token: string, version: number) => req(`/admissions/applicant/${id}/submit`, { method: 'POST', headers: { 'X-Applicant-Access-Token': token }, body: JSON.stringify({ expected_status_version: version }) }),
  eligibilityRules: (cycle_id = '') => req(`/admissions/eligibility/rules?cycle_id=${cycle_id}`),
  eligibilityQuotas: (cycle_id = '') => req(`/admissions/eligibility/quotas?cycle_id=${cycle_id}`),
  createEligibilityRule: (body: any) => req('/admissions/eligibility/rules', { method: 'POST', body: JSON.stringify(body) }),
  updateEligibilityRule: (id: string, body: any) => req(`/admissions/eligibility/rules/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  createEligibilityQuota: (body: any) => req('/admissions/eligibility/quotas', { method: 'POST', body: JSON.stringify(body) }),
  updateEligibilityQuota: (id: string, body: any) => req(`/admissions/eligibility/quotas/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  eligibilityQueue: (params: Record<string, string> = {}) => req(`/admissions/eligibility/queue?${new URLSearchParams(params)}`),
  evaluateEligibility: (id: string, expected_status_version: number) => req(`/admissions/${id}/eligibility/evaluate`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  eligibilityDetail: (id: string) => req(`/admissions/${id}/eligibility`),
  applicantEligibilityStatus: (id: string, token: string) => req(`/admissions/applicant/${id}/eligibility-status`, { headers: { 'X-Applicant-Access-Token': token } }),
  applicantOffer: (id: string, token: string) => req(`/admissions/applicant/${id}/offer`, { headers: { 'X-Applicant-Access-Token': token } }),
  respondApplicantOffer: (id: string, token: string, response: 'accept' | 'decline', expected_status_version: number) => req(`/admissions/applicant/${id}/offer/${response}`, { method: 'POST', headers: { 'X-Applicant-Access-Token': token }, body: JSON.stringify({ expected_status_version }) }),
  applicantFinance: (id: string, token: string) => req(`/admissions/applicant/${id}/finance`, { headers: { 'X-Applicant-Access-Token': token } }),
  assessmentQueue: () => req('/admissions/assessments/queue'),
  advanceAdmissionPhase4: (id: string, expected_status_version: number) => req(`/admissions/${id}/phase4/advance`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  recordAdmissionAssessment: (id: string, body: any) => req(`/admissions/${id}/assessments`, { method: 'POST', body: JSON.stringify(body) }),
  calculateAdmissionMerit: (id: string) => req(`/admissions/${id}/merit`, { method: 'POST' }),
  admissionSeatPools: (cycle_id = '') => req(`/admissions/seat-pools?cycle_id=${cycle_id}`),
  admissionSeatPoolReadiness: (applicationId: string) => req(`/admissions/${encodeURIComponent(applicationId)}/seat-pool-readiness`),
  createAdmissionSeatPool: (body: any) => req('/admissions/seat-pools', { method: 'POST', body: JSON.stringify(body) }),
  allocateAdmissionSeat: (id: string, body: any) => req(`/admissions/${id}/allocate`, { method: 'POST', body: JSON.stringify(body) }),
  recommendAdmissionOffer: (id: string, expected_status_version: number) => req(`/admissions/${id}/offer/recommend`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  issueAdmissionOffer: (id: string, expected_status_version: number) => req(`/admissions/${id}/offer/issue`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  counsellingQueue: (params: Record<string, string> = {}) => req(`/admissions/counselling/queue?${new URLSearchParams(params)}`),
  counsellingSessions: (cycle_id = '') => req(`/admissions/counselling/sessions?cycle_id=${cycle_id}`),
  createCounsellingSession: (body: any) => req('/admissions/counselling/sessions', { method: 'POST', body: JSON.stringify(body) }),
  recordCounselling: (id: string, body: any) => req(`/admissions/${id}/counselling`, { method: 'POST', body: JSON.stringify(body) }),
  admissionWaitlist: () => req('/admissions/waitlist'),
  admissionOffers: (status = '') => req(`/admissions/offers?status=${status}`),
  admissionClassAllocationOptions: (id: string) => req(`/admissions/${id}/class-allocation-options`),
  completeAdmissionClassAllocation: (id: string, body: any) => req(`/admissions/${id}/class-allocation`, { method: 'POST', body: JSON.stringify(body) }),
  resolveAdmissionFees: (id: string, expected_status_version: number, fee_structure_id?: string) => req(`/admissions/${id}/fees/resolve`, { method: 'POST', body: JSON.stringify({ expected_status_version, fee_structure_id }) }),
  issueAdmissionInvoice: (id: string, expected_status_version: number) => req(`/admissions/${id}/invoice`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  recordAdmissionPayment: (id: string, body: any) => req(`/admissions/${id}/payments`, { method: 'POST', body: JSON.stringify(body) }),
  verifyAdmissionPayment: (id: string, paymentId: string, body: any) => req(`/admissions/${id}/payments/${paymentId}/verify`, { method: 'POST', body: JSON.stringify(body) }),
  clearAdmissionFinance: (id: string, expected_status_version: number) => req(`/admissions/${id}/finance/clear`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  requestAdmissionFinalApproval: (id: string, expected_status_version: number) => req(`/admissions/${id}/final-approval`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  completeAdmissionFinalApproval: (id: string, expected_status_version: number) => req(`/admissions/${id}/final-approval/complete`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),
  admissionChecklist: (id: string) => req(`/admissions/${id}/ready-to-admit`),
  convertAdmission: (id: string, expected_status_version: number) => req(`/admissions/${id}/convert`, { method: 'POST', body: JSON.stringify({ expected_status_version }) }),

  // ---- finance ----
  invoices: () => req('/finance/invoices'),
  reviewInvoice: (invoice_id: string, body: any) => req(`/finance/invoices/${invoice_id}/review`, { method: 'POST', body: JSON.stringify(body) }),
  financeAdjustments: () => req('/finance/adjustments'),
  createAdjustment: (body: any) => req('/finance/adjustments', { method: 'POST', body: JSON.stringify(body) }),
  financeReconciliations: () => req('/finance/reconciliations'),
  createReconciliation: (body: any) => req('/finance/reconciliations', { method: 'POST', body: JSON.stringify(body) }),
  financeRefunds: () => req('/finance/refunds'),
  feeWaiverRequests: () => req('/finance/waiver-requests'),
  createFeeWaiverRequest: (body: any) => req('/finance/waiver-requests', { method: 'POST', body: JSON.stringify(body) }),
  executeFeeWaiverRequest: (waiver_id: string) => req(`/finance/waiver-requests/${waiver_id}/execute`, { method: 'POST' }),
  resubmitFeeWaiverRequest: (waiver_id: string, body: any) => req(`/finance/waiver-requests/${waiver_id}/resubmit`, { method: 'POST', body: JSON.stringify(body) }),
  createRefund: (body: any) => req('/finance/refunds', { method: 'POST', body: JSON.stringify(body) }),
  decideRefund: (refund_id: string, body: any) => req(`/finance/refunds/${refund_id}/decision`, { method: 'POST', body: JSON.stringify(body) }),
  executeRefund: (refund_id: string) => req(`/finance/refunds/${refund_id}/execute`, { method: 'POST' }),
  vendorPayments: () => req('/finance/vendor-payments'),
  createVendorPayment: (body: any) => req('/finance/vendor-payments', { method: 'POST', body: JSON.stringify(body) }),
  approveVendorPayment: (vendor_payment_id: string, body: any) => req(`/finance/vendor-payments/${vendor_payment_id}/approve`, { method: 'POST', body: JSON.stringify(body) }),
  payVendorPayment: (vendor_payment_id: string) => req(`/finance/vendor-payments/${vendor_payment_id}/pay`, { method: 'POST' }),
  dayCloses: () => req('/finance/day-closes'),
  createDayClose: (body: any) => req('/finance/day-close', { method: 'POST', body: JSON.stringify(body) }),
  academicRollovers: () => req('/academic-rollover'),
  academicRolloverReadiness: (body: { source_academic_year: string, source_semester: number, target_academic_year: string, target_semester: number }) => {
    const params = new URLSearchParams(Object.entries(body).map(([key, value]) => [key, String(value)]))
    return req(`/academic-rollover/readiness?${params.toString()}`)
  },
  academicRolloverPolicy: () => req('/academic-rollover/policy'),
  updateAcademicRolloverPolicy: (body: any) => req('/academic-rollover/policy', { method: 'PUT', body: JSON.stringify(body) }),
  startAcademicRollover: (body: any) => req('/academic-rollover', { method: 'POST', body: JSON.stringify(body) }),
  decideAcademicRollover: (id: string, body: any) => req(`/academic-rollover/${id}/decision`, { method: 'POST', body: JSON.stringify(body) }),
  submitAcademicRollover: (id: string, body: any) => req(`/academic-rollover/${id}/submit`, { method: 'POST', body: JSON.stringify(body) }),
  actionAcademicRollover: (id: string, action: string, body: any) => req(`/academic-rollover/${id}/action?action=${encodeURIComponent(action)}`, { method: 'POST', body: JSON.stringify(body) }),
  executeAcademicRollover: (id: string, body: any) => req(`/academic-rollover/${id}/execute`, { method: 'POST', body: JSON.stringify(body) }),
  budget: () => req('/finance/budget'),
  recordPayment: (invoice_id: string, amount: number, method = 'cash', reference = '', expected_workflow_version?: number) =>
    req('/finance/payment', { method: 'POST', body: JSON.stringify({ invoice_id, amount, method, reference, expected_workflow_version }) }),
  clearOfflinePayment: (payment_id: string, action: 'cleared' | 'bounced') =>
    req(`/finance/payments/${payment_id}/clear`, { method: 'POST', body: JSON.stringify({ action }) }),
  downloadFinanceReceipt: (invoice_id: string, payment_id = '') => download(`/finance/invoices/${invoice_id}/receipt.pdf${payment_id ? `?payment_id=${encodeURIComponent(payment_id)}` : ''}`),
  waiveFee: (b: any) => req('/finance/waive', { method: 'POST', body: JSON.stringify(b) }),
  feeReferenceData: () => req('/fees/reference-data'),
  feeHeads: (includeInactive = false) => req(`/fees/heads?include_inactive=${includeInactive}`),
  createFeeHead: (b: any) => req('/fees/heads', { method: 'POST', body: JSON.stringify(b) }),
  updateFeeHead: (id: string, b: any) => req(`/fees/heads/${id}`, { method: 'PUT', body: JSON.stringify(b) }),
  setFeeHeadStatus: (id: string, is_active: boolean) => req(`/fees/heads/${id}/status`, { method: 'PATCH', body: JSON.stringify({ is_active }) }),
  feeStructures: (filters: Record<string, string> = {}) => {
    const qs = new URLSearchParams(Object.entries(filters).filter(([, value]) => value))
    return req(`/fee-structures${qs.size ? `?${qs}` : ''}`)
  },
  syncFeeReferenceData: () => req('/fees/reference-data/sync', { method: 'POST' }),
  feeStructure: (id: string) => req(`/fee-structures/${id}`),
  feeStructureAffectedStudents: (id: string) => req(`/fee-structures/${id}/affected-students`),
  feeStructureImpactPreview: (id: string) => req(`/fee-structures/${id}/impact-preview`),
  createFeeStructure: (b: any) => req('/fee-structures', { method: 'POST', body: JSON.stringify(b) }),
  updateFeeStructure: (id: string, b: any) => req(`/fee-structures/${id}`, { method: 'PUT', body: JSON.stringify(b) }),
  publishFeeStructure: (id: string) => req(`/fee-structures/${id}/publish`, { method: 'POST' }),
  submitFeeStructure: (id: string) => req(`/fee-structures/${id}/submit`, { method: 'POST' }),

  // ---- library ----
  books: (q = '') => req(`/library/books?q=${encodeURIComponent(q)}`),
  addBook: (body: any) => req('/library/books', { method: 'POST', body: JSON.stringify(body) }),
  loans: () => req('/library/loans'),
  issueBook: (b: any) => req('/library/issue', { method: 'POST', body: JSON.stringify(b) }),
  returnBook: (loan_id: string) => req(`/library/return/${loan_id}`, { method: 'POST' }),

  // ---- hr ----
  leave: () => req('/hr/leave'),
  jobs: () => req('/hr/jobs'),
  decideLeave: (leave_id: string, action: string) =>
    req('/hr/leave/decide', { method: 'POST', body: JSON.stringify({ leave_id, action }) }),
  facultyLeaveRequests: (scope = 'mine') => req(`/faculty/leave-requests?scope=${encodeURIComponent(scope)}`),
  createFacultyLeave: (body: any) => req('/faculty/leave-requests', { method: 'POST', body: JSON.stringify(body) }),
  updateFacultyLeave: (id: string, body: any) => req(`/faculty/leave-requests/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  cancelFacultyLeave: (id: string) => req(`/faculty/leave-requests/${id}/cancel`, { method: 'POST' }),
  decideFacultyLeave: (id: string, body: any) => req(`/faculty/leave-requests/${id}/decide`, { method: 'POST', body: JSON.stringify(body) }),

  // ---- ops ----
  assets: (filters: Record<string, string> = {}) => {
    const params = new URLSearchParams()
    Object.entries(filters).forEach(([key, value]) => { if (value) params.set(key, value) })
    const qs = params.toString()
    return req(`/assets${qs ? `?${qs}` : ''}`)
  },
  procurement: () => req('/procurement'),
  hostel: () => req('/hostel'),
  allocateHostel: (id: string) => req(`/hostel/allocate/${id}`, { method: 'POST' }),
  transport: () => req('/transport'),
  createTransportRoute: (b: any) => req('/transport/routes', { method: 'POST', body: JSON.stringify(b) }),
  createTransportStop: (routeId: string, b: any) => req('/transport/stops', { method: 'POST', body: JSON.stringify({...b, route_id: routeId}) }),
  createTransportVehicle: (b: any) => req('/transport/vehicles', { method: 'POST', body: JSON.stringify({...b, number: b.number || b.vehicle_number, kind: b.kind || b.vehicle_type}) }),
  createTransportDriver: (b: any) => req('/transport/drivers', { method: 'POST', body: JSON.stringify({...b, license_no: b.license_no || b.license_number}) }),
  createTransportAllocation: (b: any) => req('/transport/allocations', { method: 'POST', body: JSON.stringify({...b, stop_id: b.stop_id || b.pickup_stop_id}) }),
  requestTransport: (b: any) => req('/transport/requests', { method: 'POST', body: JSON.stringify(b) }),
  approveTransportRequest: (id: string, b: any) => req(`/transport/requests/${id}/approve`, { method: 'POST', body: JSON.stringify(b) }),
  transportRoutes: () => req('/transport'),
  transportVehicles: () => req('/transport'),
  transportDrivers: () => req('/transport'),
  transportRequests: () => req('/transport'),
  transportAllocations: () => req('/transport'),
  createTransportRequest: (b: any) => req('/transport/requests', { method: 'POST', body: JSON.stringify(b) }),
  myTransportAllocation: () => req('/transport/my-allocation'),
  updateTransportVehicle: (id: string, b: any) => req(`/transport/vehicles/${id}`, { method: 'PUT', body: JSON.stringify(b) }),
  deleteTransportVehicle: (id: string) => req(`/transport/vehicles/${id}`, { method: 'DELETE' }),
  updateTransportDriver: (id: string, b: any) => req(`/transport/drivers/${id}`, { method: 'PUT', body: JSON.stringify(b) }),
  deleteTransportDriver: (id: string) => req(`/transport/drivers/${id}`, { method: 'DELETE' }),
  deleteTransportRoute: (id: string) => req(`/transport/routes/${id}`, { method: 'DELETE' }),
  updateTransportRoute: (id: string, b: any) => req(`/transport/routes/${id}`, { method: 'PUT', body: JSON.stringify(b) }),
  updateTransportStop: (routeId: string, id: string, b: any) => req(`/transport/stops/${id}`, { method: 'PUT', body: JSON.stringify({...b, route_id: routeId}) }),
  deleteTransportStop: (routeId: string, id: string) => req(`/transport/stops/${id}`, { method: 'DELETE' }),
  updateTransportAllocation: (id: string, b: any) => req(`/transport/allocations/${id}`, { method: 'PUT', body: JSON.stringify(b) }),
  deleteTransportAllocation: (id: string) => req(`/transport/allocations/${id}`, { method: 'DELETE' }),
  rejectTransportRequest: (id: string) => req(`/transport/requests/${id}/reject`, { method: 'POST' }),
  transportDriverDashboard: () => req('/transport/driver-dashboard'),
  startTransportTrip: (b: any) => req('/transport/trips/start', { method: 'POST', body: JSON.stringify(b) }),
  endTransportTrip: (id: string) => req(`/transport/trips/${id}/end`, { method: 'POST' }),
  sendTransportLocation: (b: any) => req('/transport/locations', { method: 'POST', body: JSON.stringify(b) }),
  liveTransportLocation: (id: string) => req(`/transport/live-location/${id}`),
  research: () => req('/research'),
  facultyResearchProjects: () => req('/faculty/research/projects'),
  facultyResearchProject: (id: string) => req(`/faculty/research/projects/${id}`),
  createResearchProject: (body: any) => req('/faculty/research/projects', { method: 'POST', body: JSON.stringify(body) }),
  updateResearchProject: (id: string, body: any) => req(`/faculty/research/projects/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  startResearchProject: (id: string) => req(`/faculty/research/projects/${id}/start`, { method: 'POST' }),
  addResearchProgress: (id: string, body: any) => req(`/faculty/research/projects/${id}/progress`, { method: 'POST', body: JSON.stringify(body) }),
  addResearchMilestone: (id: string, body: any) => req(`/faculty/research/projects/${id}/milestones`, { method: 'POST', body: JSON.stringify(body) }),
  completeResearchMilestone: (id: string, milestoneId: string) => req(`/faculty/research/projects/${id}/milestones/${milestoneId}/complete`, { method: 'POST' }),
  completeResearchProject: (id: string, action: 'complete' | 'close') => req(`/faculty/research/projects/${id}/complete?action=${action}`, { method: 'POST' }),
  facultyResearchPublications: () => req('/faculty/research/publications'),
  createResearchPublication: (body: any) => req('/faculty/research/publications', { method: 'POST', body: JSON.stringify(body) }),
  updateResearchPublication: (id: string, body: any) => req(`/faculty/research/publications/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  publishResearchPublication: (id: string) => req(`/faculty/research/publications/${id}/publish`, { method: 'POST' }),
  placements: () => req('/placements'),
  createPlacement: (body: any) => req('/placements', { method: 'POST', body: JSON.stringify(body) }),

  // ---- grievance ----
  grievance: () => req('/grievance'),
  raiseComplaint: (b: any) => req('/grievance', { method: 'POST', body: JSON.stringify(b) }),
  investigateComplaint: (complaint_id: string, notes = '') =>
    req('/grievance/resolve', { method: 'POST', body: JSON.stringify({ complaint_id, status: 'investigating', notes }) }),
  resolveComplaint: (complaint_id: string, status = 'resolved') =>
    req('/grievance/resolve', { method: 'POST', body: JSON.stringify({ complaint_id, status }) }),

  // ---- governance / admin ----
  governance: (semester = '') => {
    const params = new URLSearchParams()
    if (semester) params.set('semester', semester)
    const qs = params.toString()
    return req(`/governance${qs ? `?${qs}` : ''}`)
  },
  updateGovernance: (semester: string, body: any) =>
    req(`/governance/${encodeURIComponent(semester)}`, { method: 'PUT', body: JSON.stringify(body) }),
  adminUsers: () => req('/admin/users'),
  deanScopeAssignments: () => req('/academics/dean-scope-assignments'),
  createAcademicUnit: (body: any) => req('/academics/schools', { method: 'POST', body: JSON.stringify(body) }),
  createDeanScopeAssignment: (body: any) => req('/academics/dean-scope-assignments', { method: 'POST', body: JSON.stringify(body) }),
  academicAppointments: () => req('/admin/academic-appointments'),
  createHodAppointment: (body: any) => req('/academics/hod-appointments', { method: 'POST', body: JSON.stringify(body) }),
  decideHodAppointment: (id: string, decision: string, body: any) => req(`/academics/hod-appointments/${id}/decision/${decision}`, { method: 'POST', body: JSON.stringify(body) }),

  // ---- persona portals ----
  whoami: () => req('/portal/whoami'),
  studentHome: () => req('/portal/student/home'),
  studentCourses: () => req('/portal/student/courses'),
  studentCurriculumExecution: () => req('/portal/student/curriculum-execution'),
  updateStudentCourseView: (sectionId: string, body: any) =>
    req(`/portal/student/courses/${sectionId}/view`, { method: 'PUT', body: JSON.stringify(body) }),
  studentAttendance: () => req('/portal/student/attendance'),
  studentExaminations: (params: Record<string, any> = {}) => {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([key, value]) => {
      if (value == null || value === '' || value === 'all') return
      qs.set(key, String(value))
    })
    if (!qs.has('status')) qs.set('status', String(params.status || 'all'))
    return req(`/portal/student/examinations?${qs.toString()}`)
  },
  studentScores: (params: Record<string, any> = {}) => {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([key, value]) => {
      if (value == null || value === '') return
      qs.set(key, String(value))
    })
    const suffix = qs.toString()
    return req(`/portal/student/scores${suffix ? `?${suffix}` : ''}`)
  },
  studentResults: () => req('/portal/student/results'),
  studentFees: () => req('/portal/student/fees'),
  studentChallans: () => req('/portal/student/fees/challans'),
  createStudentChallan: (invoice_id: string, amount?: number) => req('/portal/student/fees/challans', { method: 'POST', body: JSON.stringify({ invoice_id, ...(amount !== undefined ? { amount } : {}) }) }),
  downloadStudentChallan: (challan_id: string) => download(`/portal/student/fees/challans/${challan_id}/pdf`),
  submitOfflineProof: (body: any) => req('/portal/student/fees/offline-proofs', { method: 'POST', body: JSON.stringify(body) }),
  createRazorpayOrder: (invoice_id: string, amount?: number) => req('/portal/student/fees/razorpay/order', { method: 'POST', body: JSON.stringify({ invoice_id, ...(amount !== undefined ? { amount } : {}) }) }),
  verifyRazorpayPayment: (body: any) => req('/portal/student/fees/razorpay/verify', { method: 'POST', body: JSON.stringify(body) }),
  downloadStudentReceipt: (invoice_id: string, payment_id = '') => download(`/portal/student/fees/invoices/${invoice_id}/receipt.pdf${payment_id ? `?payment_id=${encodeURIComponent(payment_id)}` : ''}`),
  studentDigitalId: () => req('/portal/student/digital-id'),
  facultyDigitalId: () => req('/portal/faculty/digital-id'),
  studentCalendar: (start = '') => {
    const params = new URLSearchParams()
    if (start) params.set('start', start)
    const qs = params.toString()
    return req(`/portal/student/calendar${qs ? `?${qs}` : ''}`)
  },
  createStudentCalendarPersonalEvent: (body: any) =>
    req('/portal/student/calendar/personal', { method: 'POST', body: JSON.stringify(body) }),
  updateStudentCalendarPersonalEvent: (id: string, body: any) =>
    req(`/portal/student/calendar/personal/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  deleteStudentCalendarPersonalEvent: (id: string) =>
    req(`/portal/student/calendar/personal/${id}`, { method: 'DELETE' }),
  studentTodayClasses: () => req('/portal/student/today-classes'),
  studentTasks: () => req('/portal/student/tasks'),
  studentAssignments: () => req('/portal/student/assignments'),
  studentAssignment: (id: string) => req(`/portal/student/assignments/${id}`),
  submitStudentAssignment: (id: string, body: any) => req(`/portal/student/assignments/${id}/submit`, { method: 'POST', body: JSON.stringify(body) }),
  studentUpcomingAssessments: () => req('/portal/student/upcoming-assessments'),
  studentAnnouncements: () => req('/portal/student/announcements'),
  studentLibraryLoans: () => req('/portal/student/library-loans'),
  facultyHome: () => req('/portal/faculty/home'),
  facultySelfProfile: () => req('/portal/faculty/profile'),
  updateFacultySelfProfile: (body: any) => req('/portal/faculty/profile', { method: 'PUT', body: JSON.stringify(body) }),
  facultyPayroll: (month?: string) => req(`/portal/payroll/me${month ? `?month=${encodeURIComponent(month)}` : ''}`),
  facultyCourseCoordination: () => req('/portal/faculty/course-coordination'),
  facultyAcademicRisk: () => req('/portal/faculty/academic-risk'),
  facultyCourseRegistrations: () => req('/portal/faculty/course-registrations'),
  facultyAnnouncements: () => req('/portal/faculty/announcements'),
  facultySelfCheckIn: () => req('/portal/faculty/self-check-in'),
  checkInFaculty: (body: any = {}) => req('/portal/faculty/self-check-in', { method: 'POST', body: JSON.stringify(body) }),
  facultySchedule: (weekStart = '') => req(`/portal/faculty/schedule${weekStart ? `?week_start=${encodeURIComponent(weekStart)}` : ''}`),
  facultySections: () => req('/portal/faculty/sections'),
  facultyMentees: () => req('/portal/faculty/mentees'),
  facultyMentee: (id: string) => req(`/portal/faculty/mentees/${id}`),
  mentoringCases: (scope = 'mine') => req(`/portal/faculty/mentoring-cases?scope=${scope}`),
  mentoringCase: (id: string) => req(`/portal/faculty/mentoring-cases/${id}`),
  createMentoringCase: (studentId: string, body: any) => req(`/portal/faculty/mentees/${studentId}/mentoring-cases`, { method: 'POST', body: JSON.stringify(body) }),
  updateMentoringCase: (id: string, body: any) => req(`/portal/faculty/mentoring-cases/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  addMentoringNote: (id: string, body: any) => req(`/portal/faculty/mentoring-cases/${id}/notes`, { method: 'POST', body: JSON.stringify(body) }),
  scheduleMentoringFollowUp: (id: string, body: any) => req(`/portal/faculty/mentoring-cases/${id}/follow-ups`, { method: 'POST', body: JSON.stringify(body) }),
  completeMentoringFollowUp: (id: string, followUpId: string, body: any) => req(`/portal/faculty/mentoring-cases/${id}/follow-ups/${followUpId}/complete`, { method: 'POST', body: JSON.stringify(body) }),
  referMentoringCase: (id: string, body: any) => req(`/portal/faculty/mentoring-cases/${id}/refer`, { method: 'POST', body: JSON.stringify(body) }),
  closeMentoringCase: (id: string, action: 'resolve' | 'close') => req(`/portal/faculty/mentoring-cases/${id}/close?action=${action}`, { method: 'POST' }),
  facultyMaterials: () => req('/portal/faculty/materials'),
  facultyAssessmentMarks: (id: string) => req(`/portal/faculty/assessment/${id}/marks`),
  createFacultyMaterial: (body: any) => req('/portal/faculty/materials', { method: 'POST', body: JSON.stringify(body) }),
  studentMaterials: () => req('/portal/student/materials'),
  facultySectionStudents: (id: string) => req(`/portal/faculty/section/${id}/students`),
  parentHome: () => req('/portal/parent/home'),
  createParentRazorpayOrder: (invoice_id: string, amount?: number) => req('/portal/parent/fees/razorpay/order', { method: 'POST', body: JSON.stringify({ invoice_id, ...(amount !== undefined ? { amount } : {}) }) }),
  verifyParentRazorpayPayment: (body: any) => req('/portal/parent/fees/razorpay/verify', { method: 'POST', body: JSON.stringify(body) }),
  downloadParentReceipt: (invoice_id: string) => download(`/portal/parent/fees/invoices/${invoice_id}/receipt.pdf`),
  pendingPayments: () => req('/finance/payments/pending'),
  verifyOfflinePayment: (payment_id: string, action: string, remarks = '') => req(`/finance/payments/${payment_id}/clear`, { method: 'POST', body: JSON.stringify({ action, remarks }) }),

  // ---- integrations ----
  integrations: () => req('/integrations'),
  toggleIntegration: (key: string) => req('/integrations/toggle', { method: 'POST', body: JSON.stringify({ key }) }),
  syncIntegration: (key: string) => req('/integrations/sync', { method: 'POST', body: JSON.stringify({ key }) }),
}

export function saveSession(token: string, user: any) {
  clearReadCache()
  localStorage.setItem('icms_token', token)
  localStorage.setItem('icms_user', JSON.stringify(user))
}
export function getUser() {
  const u = localStorage.getItem('icms_user')
  return u ? JSON.parse(u) : null
}
export function logout() {
  localStorage.removeItem('icms_token')
  localStorage.removeItem('icms_user')
}
