import type { ReactNode } from "react";
import "./escort.css";

const NAV = [
  ["/pad/", "预约端"],
  ["/console/", "陪诊工作台"],
  ["/family/", "家属端"],
] as const;

export function VisitShell({
  section,
  onLogout,
  children,
}: {
  section: (typeof NAV)[number][0];
  onLogout?: () => void;
  children: ReactNode;
}) {
  return (
    <div className="escort">
      <header className="escort-header">
        <div className="escort-bar">
          <a className="escort-brand" href="/pad/">滴滴陪诊 <small>教学演示</small></a>
          <nav aria-label="陪诊演示入口">
            {NAV.map(([href, label]) => (
              <a key={href} href={href} aria-current={href === section ? "page" : undefined}>
                {label}
              </a>
            ))}
          </nav>
          {onLogout && <button type="button" onClick={onLogout}>退出登录</button>}
        </div>
      </header>
      <main className="escort-main">{children}</main>
      <footer className="escort-foot">
        <span>请使用虚构就医信息</span>
      </footer>
    </div>
  );
}
