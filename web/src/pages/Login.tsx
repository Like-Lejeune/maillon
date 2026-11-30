import { useState, type FormEvent } from "react";

import { ApiError } from "../api";
import { useAuth } from "../auth";
import { useI18n } from "../i18n";
import { Link, useRouter } from "../router";
import { AuthLayout, Field } from "./AuthLayout";

export function Login() {
  const { login } = useAuth();
  const { navigate } = useRouter();
  const { t } = useI18n();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!email.trim() || !password) {
      setError(t("login.missing"));
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await login(email.trim(), password);
      navigate("/espace", { replace: true });
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : t("login.failed"));
      setSubmitting(false);
    }
  }

  return (
    <AuthLayout title={t("login.title")} lead={t("login.lead")}>
      <form onSubmit={onSubmit} noValidate className="form">
        <Field
          id="email"
          label={t("field.email")}
          type="email"
          autoComplete="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          required
        />
        <Field
          id="password"
          label={t("field.password")}
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
        <div role="alert" aria-live="assertive" className={error ? "form-error" : "sr-only"}>
          {error}
        </div>
        <button type="submit" className="button primary" disabled={submitting}>
          {submitting ? t("login.submitting") : t("login.submit")}
        </button>
      </form>
      <p className="switch">
        {t("login.noAccount")} <Link to="/inscription">{t("login.createAccount")}</Link>
      </p>
    </AuthLayout>
  );
}
