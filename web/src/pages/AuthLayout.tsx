import type { ReactNode } from "react";

import { Logo } from "../Logo";
import { LanguageSwitch, useI18n } from "../i18n";
import { Link } from "../router";

export function AuthLayout({ title, lead, children }: { title: string; lead: string; children: ReactNode }) {
  const { t } = useI18n();
  return (
    <div className="auth-page">
      <aside className="brand-panel">
        <Link to="/" className="brand" aria-label="Maillon">
          <Logo tone="dark" height={36} />
        </Link>
        <div className="brand-copy">
          <p className="brand-tagline">{t("brand.tagline")}</p>
          <p className="brand-pitch">{t("brand.pitch")}</p>
          <ul className="brand-points">
            <li>{t("brand.point1")}</li>
            <li>{t("brand.point2")}</li>
            <li>{t("brand.point3")}</li>
          </ul>
        </div>
        <div className="brand-watermark" aria-hidden="true">
          <Logo tone="dark" markOnly height={150} title="" />
        </div>
      </aside>
      <div className="auth-side">
        <main className="auth-card">
          <div className="auth-top">
            <span className="auth-mark" aria-hidden="true">
              <Logo markOnly height={22} title="" />
            </span>
            <LanguageSwitch className="link-button" />
          </div>
          <h1>{title}</h1>
          <p className="muted">{lead}</p>
          {children}
        </main>
      </div>
    </div>
  );
}

export function Field({
  id,
  label,
  error,
  hint,
  ...input
}: {
  id: string;
  label: string;
  error?: string | null;
  hint?: string;
} & React.InputHTMLAttributes<HTMLInputElement>) {
  const describedBy = [hint && !error ? `${id}-hint` : null, error ? `${id}-error` : null].filter(Boolean).join(" ");
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input id={id} aria-invalid={error ? true : undefined} aria-describedby={describedBy || undefined} {...input} />
      {hint && !error && (
        <p id={`${id}-hint`} className="hint">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} className="field-error">
          {error}
        </p>
      )}
    </div>
  );
}
