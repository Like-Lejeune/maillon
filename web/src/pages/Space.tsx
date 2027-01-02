import { useState } from "react";

import type { Role } from "../api";
import { Logo } from "../Logo";
import { useAuth } from "../auth";
import { LanguageSwitch, useI18n, type MessageKey } from "../i18n";
import { useRouter } from "../router";
import { ClientDashboard } from "./ClientDashboard";

const SPACES: Record<Role, { label: MessageKey; lead: MessageKey }> = {
  client: { label: "space.client", lead: "space.clientLead" },
  provider: { label: "space.provider", lead: "space.providerLead" },
  admin: { label: "space.admin", lead: "space.adminLead" },
};

export function Space() {
  const { user, logout } = useAuth();
  const { navigate } = useRouter();
  const { t } = useI18n();
  const [leaving, setLeaving] = useState(false);
  if (!user) return null;
  const space = SPACES[user.role];

  async function onLogout() {
    setLeaving(true);
    await logout();
    navigate("/connexion", { replace: true });
  }

  return (
    <div className="shell">
      <header className="topbar">
        <span className="brand">
          <Logo height={26} />
        </span>
        <span className="space-label">{t(space.label)}</span>
        <span className="spacer" />
        <span className="who">{user.email}</span>
        <LanguageSwitch className="button" />
        <button type="button" className="button" onClick={onLogout} disabled={leaving}>
          {t("space.logout")}
        </button>
      </header>
      <main className="content">
        <div className="page-head">
          <h1>{user.role === "client" ? t("space.dashboard") : t("space.hello", { name: user.name })}</h1>
          <p className="muted">{t(space.lead)}</p>
        </div>
        {user.role === "client" ? (
          <ClientDashboard />
        ) : (
          <section className="panel">
            <h2>{t("space.soon")}</h2>
            <p>{t("space.soonText")}</p>
          </section>
        )}
      </main>
    </div>
  );
}
