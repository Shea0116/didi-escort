export type EscortFetch = (path: string, init?: RequestInit) => Promise<Response>;

export const SLOT_HOURS = [8, 9, 10, 11, 13, 14, 15, 16, 17] as const;
export const MORNING_SLOTS = ["08:00", "09:00", "10:00", "11:00"] as const;
export const AFTERNOON_SLOTS = ["13:00", "14:00", "15:00", "16:00", "17:00"] as const;
export const SLOT_TIMES = [...MORNING_SLOTS, ...AFTERNOON_SLOTS] as const;

export const STEPS = {
  registration: "挂号协助",
  payment: "缴费协助",
  examination: "检查陪同",
  medicine_pickup: "取药协助",
  communication: "医患沟通协助",
  companionship: "情感陪伴",
} as const;

export const STATUSES = {
  requested: "待接单",
  accepted: "已接单",
  in_service: "陪诊中",
  interrupted: "中断结束",
  completed: "已完成",
  cancelled: "已取消",
  declined: "已拒单",
} as const;

export type Step = keyof typeof STEPS;
export type Status = keyof typeof STATUSES;
export type Action = "accept" | "decline" | "start" | "finish" | "step";

export interface Companion {
  companion_id: string;
  name: string;
  service_focus: string;
}

export interface Booking {
  booking_id: string;
  patient_name: string;
  companion_name: string;
  hospital: string;
  department: string;
  scheduled_at: string;
  share_with_family: boolean;
  status: Status;
  steps: Step[];
  pending_interruption: boolean;
  events: { reason?: string; action: Action | "exception" | "resolve" | "booked" | "cancel"; at: string; step?: Step }[];
}

export class VisitError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function visitRequest<T>(
  send: EscortFetch,
  path: string,
  init?: RequestInit,
): Promise<T> {
  const response = await send(`/api/escort${path}`, init);
  if (response.ok) return (await response.json()) as T;
  if (response.status === 401) throw new VisitError(401, "登录已过期，请重新登录。");
  const error = await response.json().catch(() => null);
  const fallback = response.status === 422
    ? "请检查预约信息后重试。"
    : "服务暂不可用，请稍后重试。";
  throw new VisitError(response.status, typeof error?.detail === "string" ? error.detail : fallback);
}

export function postJson(body?: unknown): RequestInit {
  if (body === undefined) return { method: "POST" };
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

const displayTime = new Intl.DateTimeFormat("zh-CN", {
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: "Asia/Shanghai",
});

export function visitTime(value: string): string {
  return displayTime.format(new Date(value));
}

export function errorText(error: unknown): string {
  return error instanceof VisitError ? error.message : "暂时无法连接服务，请稍后重试。";
}
