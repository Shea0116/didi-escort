import { FamilyRehabPlans } from "./RehabPlan";
import { FamilyQuestions } from "./VisitAssistant";
import { useState } from "react";
import { BookingActions, BookingCard, BookingList, Refresh, useBookings } from "./BookingViews";
import type { EscortFetch, Status } from "./api";

const views: { label: string; match: readonly Status[] | null }[] = [
  { label: "全部", match: null },
  { label: "待接单", match: ["requested"] },
  { label: "待服务", match: ["accepted"] },
  { label: "陪诊中", match: ["in_service"] },
  { label: "已结束", match: ["interrupted", "completed", "cancelled", "declined"] },
];

export function StaffVisits({
  send, name, isAdmin,
}: {
  send: EscortFetch;
  name: string;
  isAdmin: boolean;
}) {
  const bookings = useBookings(send, "/staff/bookings");
  const [view, setView] = useState(0);
  const current = views[view].match;
  const visible = current === null
    ? bookings.items
    : bookings.items?.filter((item) => current.includes(item.status)) ?? null;
  return (
    <>
      <header className="escort-intro">
        <h1>{isAdmin ? "陪诊预约总览" : "陪诊工作台"}</h1>
        <p>{name} · {isAdmin ? "查看全部预约的服务进度" : "接收预约并记录到院陪诊各环节"}</p>
      </header>
      <section className="staff-bookings" aria-label="陪诊预约">
        <div className="escort-row escort-section-head">
          <div className="escort-tabs" role="group" aria-label="按预约状态筛选">
            {views.map(({ label }, index) => (
              <button key={label} className="escort-button" type="button" aria-pressed={view === index} onClick={() => setView(index)}>
                {label}
              </button>
            ))}
          </div>
          <Refresh {...bookings} />
        </div>
        <BookingList items={visible} error={bookings.error} empty="当前状态下暂无预约。">
          {(booking) => (
            <BookingCard key={booking.booking_id} booking={booking} showPatient>
              {!isAdmin && <BookingActions booking={booking} mode="staff" send={send} onUpdate={bookings.apply} />}
            </BookingCard>
          )}
        </BookingList>
      </section>
    </>
  );
}

export function FamilyVisits({ send }: { send: EscortFetch }) {
  const bookings = useBookings(send, "/family/bookings");
  return (
    <>
      <header className="escort-intro">
        <h1>家人陪诊进度</h1>
        <p>查看已绑定家人主动共享的预约和到院服务记录。</p>
      </header>
      <div className="family-layout">
        <FamilyQuestions send={send} reload={bookings.reload} items={bookings.items} />
        <section aria-labelledby="family-bookings">
          <div className="escort-row escort-section-head">
            <h2 id="family-bookings">共享预约</h2>
            <Refresh {...bookings} />
          </div>
          <BookingList {...bookings} empty="暂无共享预约。家人下单时同意共享后，预约会出现在这里。">
            {(booking) => <BookingCard key={booking.booking_id} booking={booking} showPatient />}
          </BookingList>
          <FamilyRehabPlans send={send} />
        </section>
      </div>
    </>
  );
}
