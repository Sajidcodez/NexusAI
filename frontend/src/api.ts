export const sourceTypes = {
  internal_policy: 'Internal policies',
  internal_reference: 'Company references',
  internal_record: 'Operational records',
  regulation: 'Regulations',
  guidance: 'Guidance',
  vendor_documentation: 'Vendor documentation',
} as const;

export type SourceType = keyof typeof sourceTypes;
export type Mode = 'search' | 'answers';

export interface Locator {
  page?: number;
  section_reference?: string;
  anchor?: string;
  start_line?: number;
  heading?: string;
}

export interface Citation {
  document_id: string;
  version_id: string;
  title: string;
  knowledge_type: SourceType;
  is_synthetic: boolean;
  edition_status: 'current' | 'historical';
  effective_date: string | null;
  publication_date: string | null;
  edition: string | null;
  source_url: string | null;
  locator: Locator;
}

export interface Employee {
  employee_id: string;
}

export interface SearchRequest {
  question: string;
  source_type?: SourceType;
  as_of?: string;
  limit: number;
}

export interface SearchResult {
  status: 'evidence_found' | 'answered' | 'insufficient_evidence';
  answer: string;
  as_of_date: string;
  unmatched_section_references?: string[];
  direct_answer?: boolean;
  sources: Array<{citation: Citation; excerpt?: string; id?: number}>;
}

export interface SourceSection extends Locator {
  text: string;
}

export interface SourceDocument {
  citation: Citation;
  sections: SourceSection[];
}

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string) {
    super(code);
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body) headers.set('Content-Type', 'application/json');
  headers.set('Accept', 'application/json');
  let response: Response;
  try {
    response = await fetch(path, {...options, headers, credentials: 'same-origin', cache: 'no-store'});
  } catch (error) {
    if (options.signal?.aborted) throw error;
    throw new ApiError(0, 'connection_failed');
  }
  if (response.status === 204) return undefined as T;
  const json = response.headers.get('content-type')?.includes('application/json')
    ? await response.json().catch(() => null)
    : null;
  if (!response.ok) throw new ApiError(response.status, json?.detail?.code ?? 'request_failed');
  if (json === null) throw new ApiError(0, 'invalid_response');
  return json as T;
}

export function session(signal?: AbortSignal) {
  return request<Employee>('/v1/session', {signal});
}

export function login(username: string, password: string) {
  return request<Employee>('/v1/session/login', {
    method: 'POST', body: JSON.stringify({username, password}),
  });
}

export function logout() {
  return request<void>('/v1/session/logout', {method: 'POST'});
}

export function retrieve(mode: Mode, input: SearchRequest, signal: AbortSignal) {
  return request<SearchResult>(`/v1/${mode}`, {method: 'POST', body: JSON.stringify(input), signal});
}

export function openSource(citation: Citation, asOf: string, signal: AbortSignal) {
  const id = encodeURIComponent(citation.document_id);
  const version = encodeURIComponent(citation.version_id);
  const date = asOf ? `?${new URLSearchParams({as_of: asOf})}` : '';
  return request<SourceDocument>(`/v1/sources/${id}/${version}${date}`, {signal});
}

export function messageFor(error: unknown) {
  if (!(error instanceof ApiError) || error.status === 0) {
    return 'The NexusAI API could not be reached. Check that it is running and try again.';
  }
  switch (error.code) {
    case 'invalid_credentials':
      return 'That username or password didn’t work. Use the username you created, such as myuser.';
    case 'generation_disabled':
      return 'Generated answers are turned off on this server. Use Search for local evidence.';
    case 'answer_provider_unavailable':
    case 'answer_provider_failed':
      return 'The answer model is unavailable. You can still use Search.';
    case 'source_unavailable':
      return 'This source isn’t available to your account for that date.';
    case 'invalid_request':
      return 'Check your question and filters, then try again.';
    default:
      return 'NexusAI couldn’t complete the request. Try again.';
  }
}
