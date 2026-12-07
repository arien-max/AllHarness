// Shared ambient declarations for zero-build AllHarness Cockpit JS modules.

interface AllHarnessTask {
  id: number;
  title?: string;
  agent?: string;
  status?: string;
  scope?: string[];
  worktree?: string;
  project?: string;
  exclusiveLock?: boolean;
}

interface AllHarnessWorktreeInfo {
  path: string;
  name?: string;
  branch?: string;
  isMain?: boolean;
  orphan?: boolean;
  dirtyCount?: number;
  aheadCount?: number;
  behindCount?: number;
  source?: string;
  locked?: boolean;
  lockReason?: string;
  unregistered?: boolean;
  autoAction?: string;
  healReason?: string;
  healReasonEn?: string;
  ephemeral?: boolean;
  clientHistory?: boolean;
  exists?: boolean;
  prunable?: boolean;
  stale?: boolean;
  pooled?: boolean;
  managed?: boolean;
}

interface AllHarnessState {
  role?: string;
  project?: string;
  defaultProject?: string;
  selectedTaskId?: number;
  harnesses?: {
    worktrees?: AllHarnessWorktreeInfo[];
  };
}

declare var state: AllHarnessState;

declare function $(id: string): HTMLElement | null;
declare function esc(value: any): string;
declare function t(key: string): string;
declare function currentLang(): string;
declare function operator(): string;
declare function authHeaders(): Record<string, string>;
declare function logOp(msg: string, isError?: boolean): void;
declare function refreshCore(force?: boolean): void;
declare function selectTask(taskId: number): void;
declare function postBoard(endpoint: string, payload: Record<string, any>, timeoutMs?: number): Promise<{ ok: boolean; status: number; body: any }>;
declare function fetchJson(url: string, init?: RequestInit, timeoutMs?: number): Promise<{ ok: boolean; status: number; body: any }>;

interface Window {
  state?: AllHarnessState;
  wtRenderTaskCard?: (task: AllHarnessTask) => string;
  ahOpenDiffReviewModal?: (data: any, taskId: number) => void;
  ahOpenRemoteApprovalModal?: (taskId?: number) => void;
  __ALLHARNESS_EXTENSIONS__?: {
    ok: boolean;
    profile: string;
    enabled: string[];
    disabled: string[];
  };
}
