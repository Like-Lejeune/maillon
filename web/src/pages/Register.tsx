import { useState, type FormEvent } from "react";

import { ApiError } from "../api";
import { useAuth } from "../auth";
import { useI18n, type MessageKey } from "../i18n";
import { Link, useRouter } from "../router";
import { AuthLayout, Field } from "./AuthLayout";

type AccountType = "client" | "provider";

const MIN_PASSWORD = 10;

const ACCOUNT_TYPES: { value: AccountType; title: MessageKey; text: MessageKey }[] = [
  { value: "client", title: "register.client", text: "register.clientText" },
  { value: "provider", title: "register.provider", text: "register.providerText" },
];

export function Register() {
  const { register } = useAuth();
  const { navigate } = useRouter();
  const { t } = useI18n();
  const [role, setRole] = useState<AccountType>("client");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  function validate(): Record<string, string> {
    const errors: Record<string, string> = {};
    if (!name.trim()) errors.name = t("register.nameMissing");
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) errors.email = t("register.emailInvalid");
    if (password.length < MIN_PASSWORD) errors.password = t("register.passwordShort", { min: MIN_PASSWORD });
    return errors;
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    const errors = validate();
    setFieldErrors(errors);
    setError(null);
    if (Object.keys(errors).length) return;

    setSubmitting(true);
    try {
      await register({ email: email.trim(), password, name: name.trim(), role });
      navigate("/espace", { replace: true });
    } catch (caught) {
      if (caught instanceof ApiError && caught.param && ["email", "password", "name"].includes(caught.param)) {
        setFieldErrors({ [caught.param]: caught.message });
      } else {
        setError(caught instanceof ApiError ? caught.message : t("register.failed"));
      }
      setSubmitting(false);
    }
  }

  return (
    <AuthLayout title={t("register.title")} lead={t("register.lead")}>
      <form onSubmit={onSubmit} noValidate className="form">
        <fieldset className="choice">
          <legend>{t("register.accountType")}</legend>
          {ACCOUNT_TYPES.map((type) => (
            <label key={type.value} className={role === type.value ? "choice-item selected" : "choice-item"}>
              <input
                type="radio"
                name="role"
                value={type.value}
                checked={role === type.value}
                onChange={() => setRole(type.value)}
              />
              <span>
                <strong>{t(type.title)}</strong>
                <span className="muted">{t(type.text)}</span>
              </span>
            </label>
          ))}
        </fieldset>
        <Field
          id="name"
          label={t("register.name")}
          autoComplete="organization"
          value={name}
          onChange={(e) => setName(e.target.value)}
          error={fieldErrors.name}
          required
        />
        <Field
          id="email"
          label={t("field.email")}
          type="email"
          autoComplete="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          error={fieldErrors.email}
          required
        />
        <Field
          id="password"
          label={t("field.password")}
          type="password"
          autoComplete="new-password"
          hint={t("register.passwordHint", { min: MIN_PASSWORD })}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          error={fieldErrors.password}
          required
        />
        <div role="alert" aria-live="assertive" className={error ? "form-error" : "sr-only"}>
          {error}
        </div>
        <button type="submit" className="button primary" disabled={submitting}>
          {submitting ? t("register.submitting") : t("register.submit")}
        </button>
      </form>
      <p className="switch">
        {t("register.hasAccount")} <Link to="/connexion">{t("register.signIn")}</Link>
      </p>
    </AuthLayout>
  );
}
