// Interface bilingue français / anglais.
//
// La langue choisie est gardée dans le navigateur ; à la première visite, celle
// du navigateur est reprise (anglais si elle commence par « en », sinon
// français). Elle est aussi envoyée à l'API (Accept-Language), qui répond dans
// la même langue.

import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

export type Language = "fr" | "en";

const STORAGE_KEY = "maillon.lang";

const fr = {
  "app.loading": "Chargement…",
  "app.notFound": "Page introuvable",
  "app.backHome": "Retour à l'accueil",
  "lang.switch": "English",
  "lang.switchLabel": "Passer l'interface en anglais",

  "brand.tagline": "Chaque machine compte.",
  "brand.pitch": "Le calcul IA fourni par un réseau d'ordinateurs, payé en FCFA.",
  "brand.point1": "Fournisseurs : vos PC travaillent quand vous ne vous en servez pas.",
  "brand.point2": "Développeurs : une API compatible OpenAI.",
  "brand.point3": "Entreprises : vos données restent chez vous.",

  "field.email": "Adresse e-mail",
  "field.password": "Mot de passe",

  "login.title": "Connexion",
  "login.lead": "Accédez à votre espace client, fournisseur ou administrateur.",
  "login.missing": "Saisissez votre adresse e-mail et votre mot de passe.",
  "login.failed": "Connexion impossible, réessayez.",
  "login.submitting": "Connexion…",
  "login.submit": "Se connecter",
  "login.noAccount": "Pas encore de compte ?",
  "login.createAccount": "Créer un compte",

  "register.title": "Créer un compte",
  "register.lead": "Choisissez votre usage : vous ne pourrez pas le changer ensuite.",
  "register.accountType": "Type de compte",
  "register.client": "Client",
  "register.clientText": "J'utilise l'API pour faire tourner des modèles d'IA.",
  "register.provider": "Fournisseur",
  "register.providerText": "Je mets mes ordinateurs, avec ou sans carte graphique, à disposition du réseau.",
  "register.name": "Nom ou structure",
  "register.nameMissing": "Indiquez votre nom ou celui de votre structure.",
  "register.emailInvalid": "Adresse e-mail invalide.",
  "register.passwordShort": "Au moins {min} caractères.",
  "register.passwordHint": "{min} caractères minimum.",
  "register.failed": "Inscription impossible, réessayez.",
  "register.submitting": "Création…",
  "register.submit": "Créer mon compte",
  "register.hasAccount": "Déjà un compte ?",
  "register.signIn": "Se connecter",

  "space.client": "Espace client",
  "space.clientLead": "Solde, clés et consommation de votre compte.",
  "space.provider": "Espace fournisseur",
  "space.providerLead": "Vos machines, leurs gains et l'installation de l'agent.",
  "space.admin": "Administration",
  "space.adminLead": "État du réseau, machines, tâches, recharges et paiements.",
  "space.logout": "Se déconnecter",
  "space.dashboard": "Tableau de bord",
  "space.hello": "Bonjour {name}",
  "space.soon": "Bientôt ici",
  "space.soonText": "Cet espace ouvre très bientôt.",

  "dash.loadFailed": "Chargement impossible.",
  "dash.loading": "Chargement du tableau de bord…",
  "dash.balance": "Solde disponible",
  "dash.credits": "{amount} crédits",
  "dash.reserved": "dont {amount} bloqués par des requêtes en cours",
  "dash.topupHint": "Recharge sur demande auprès de l'équipe",
  "dash.requests": "Requêtes, 7 derniers jours",
  "dash.allKeys": "Toutes clés confondues",
  "dash.tokens": "Tokens, 7 derniers jours",
  "dash.inOut": "Entrée et sortie",

  "keys.title": "Clés API",
  "keys.create": "Créer une clé",
  "keys.nameMissing": "Donnez un nom à la clé, par exemple « Production ».",
  "keys.createFailed": "Création impossible, réessayez.",
  "keys.name": "Nom de la clé",
  "keys.creating": "Création…",
  "keys.createShort": "Créer",
  "keys.cancel": "Annuler",
  "keys.empty": "Aucune clé pour l'instant. Créez-en une pour appeler l'API.",
  "keys.colName": "Nom",
  "keys.colPrefix": "Préfixe",
  "keys.colLastUsed": "Dernière utilisation",
  "keys.colLimit": "Limite par minute",
  "keys.colAction": "Action",
  "keys.created": "Clé « {name} » créée.",
  "keys.copyNow": "Copiez-la maintenant : elle ne sera plus jamais affichée.",
  "keys.key": "Clé API",
  "keys.copied": "Copiée",
  "keys.copy": "Copier",
  "keys.done": "J'ai copié la clé",
  "keys.revokeFailed": "Révocation impossible.",
  "keys.revokedOn": "Révoquée le {date}",
  "keys.neverUsed": "Jamais utilisée",
  "keys.revoked": "Révoquée",
  "keys.revokeWarning": "Les appels avec cette clé seront refusés immédiatement.",
  "keys.revoking": "Révocation…",
  "keys.confirm": "Confirmer",
  "keys.revoke": "Révoquer",
  "keys.revokeLabel": "Révoquer la clé {name}",

  "first.title": "Premier appel",
  "first.text":
    "L'API suit le format OpenAI : un code existant fonctionne en changeant l'adresse et la clé. Chaque requête est débitée de votre solde selon les tokens consommés.",
  "first.model": "<nom du modèle>",
  "first.hello": "Bonjour",

  "ledger.title": "Derniers mouvements",
  "ledger.empty": "Aucun mouvement pour l'instant. Votre première recharge apparaîtra ici.",
  "ledger.date": "Date",
  "ledger.type": "Type",
  "ledger.detail": "Détail",
  "ledger.amount": "Montant",
  "ledger.after": "Solde après",
  "ledger.topup": "Recharge",
  "ledger.job_debit": "Consommation",
  "ledger.provider_earning": "Gain",
  "ledger.commission": "Commission",
  "ledger.payout": "Paiement",
  "ledger.adjustment": "Ajustement",
} as const;

export type MessageKey = keyof typeof fr;

const en: Record<MessageKey, string> = {
  "app.loading": "Loading…",
  "app.notFound": "Page not found",
  "app.backHome": "Back to home",
  "lang.switch": "Français",
  "lang.switchLabel": "Switch the interface to French",

  "brand.tagline": "Every machine counts.",
  "brand.pitch": "AI compute delivered by a network of computers, paid in CFA francs.",
  "brand.point1": "Providers: your PCs work when you are not using them.",
  "brand.point2": "Developers: an OpenAI-compatible API.",
  "brand.point3": "Companies: your data stays with you.",

  "field.email": "Email address",
  "field.password": "Password",

  "login.title": "Sign in",
  "login.lead": "Access your client, provider or administrator space.",
  "login.missing": "Enter your email address and password.",
  "login.failed": "Sign-in failed, please retry.",
  "login.submitting": "Signing in…",
  "login.submit": "Sign in",
  "login.noAccount": "No account yet?",
  "login.createAccount": "Create an account",

  "register.title": "Create an account",
  "register.lead": "Choose how you will use Maillon: this cannot be changed later.",
  "register.accountType": "Account type",
  "register.client": "Client",
  "register.clientText": "I use the API to run AI models.",
  "register.provider": "Provider",
  "register.providerText": "I make my computers, with or without a graphics card, available to the network.",
  "register.name": "Name or organisation",
  "register.nameMissing": "Enter your name or your organisation's name.",
  "register.emailInvalid": "Invalid email address.",
  "register.passwordShort": "At least {min} characters.",
  "register.passwordHint": "{min} characters minimum.",
  "register.failed": "Sign-up failed, please retry.",
  "register.submitting": "Creating…",
  "register.submit": "Create my account",
  "register.hasAccount": "Already have an account?",
  "register.signIn": "Sign in",

  "space.client": "Client space",
  "space.clientLead": "Your balance, keys and usage.",
  "space.provider": "Provider space",
  "space.providerLead": "Your machines, their earnings and the agent installation.",
  "space.admin": "Administration",
  "space.adminLead": "Network status, machines, jobs, top-ups and payouts.",
  "space.logout": "Sign out",
  "space.dashboard": "Dashboard",
  "space.hello": "Hello {name}",
  "space.soon": "Coming soon",
  "space.soonText": "This space opens very soon.",

  "dash.loadFailed": "Could not load the dashboard.",
  "dash.loading": "Loading the dashboard…",
  "dash.balance": "Available balance",
  "dash.credits": "{amount} credits",
  "dash.reserved": "including {amount} held by requests in progress",
  "dash.topupHint": "Top-ups on request from the team",
  "dash.requests": "Requests, last 7 days",
  "dash.allKeys": "All keys",
  "dash.tokens": "Tokens, last 7 days",
  "dash.inOut": "Input and output",

  "keys.title": "API keys",
  "keys.create": "Create a key",
  "keys.nameMissing": "Give the key a name, for example “Production”.",
  "keys.createFailed": "Could not create the key, please retry.",
  "keys.name": "Key name",
  "keys.creating": "Creating…",
  "keys.createShort": "Create",
  "keys.cancel": "Cancel",
  "keys.empty": "No keys yet. Create one to call the API.",
  "keys.colName": "Name",
  "keys.colPrefix": "Prefix",
  "keys.colLastUsed": "Last used",
  "keys.colLimit": "Limit per minute",
  "keys.colAction": "Action",
  "keys.created": "Key “{name}” created.",
  "keys.copyNow": "Copy it now: it will never be shown again.",
  "keys.key": "API key",
  "keys.copied": "Copied",
  "keys.copy": "Copy",
  "keys.done": "I have copied the key",
  "keys.revokeFailed": "Could not revoke the key.",
  "keys.revokedOn": "Revoked on {date}",
  "keys.neverUsed": "Never used",
  "keys.revoked": "Revoked",
  "keys.revokeWarning": "Calls with this key will be refused immediately.",
  "keys.revoking": "Revoking…",
  "keys.confirm": "Confirm",
  "keys.revoke": "Revoke",
  "keys.revokeLabel": "Revoke key {name}",

  "first.title": "First call",
  "first.text":
    "The API follows the OpenAI format: existing code works by changing the address and the key. Each request is charged to your balance based on the tokens used.",
  "first.model": "<model name>",
  "first.hello": "Hello",

  "ledger.title": "Recent transactions",
  "ledger.empty": "No transactions yet. Your first top-up will appear here.",
  "ledger.date": "Date",
  "ledger.type": "Type",
  "ledger.detail": "Details",
  "ledger.amount": "Amount",
  "ledger.after": "Balance after",
  "ledger.topup": "Top-up",
  "ledger.job_debit": "Usage",
  "ledger.provider_earning": "Earning",
  "ledger.commission": "Commission",
  "ledger.payout": "Payout",
  "ledger.adjustment": "Adjustment",
};

const MESSAGES: Record<Language, Record<MessageKey, string>> = { fr, en };

function initialLanguage(): Language {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved === "fr" || saved === "en") return saved;
  } catch {
    // Stockage indisponible : on suit le navigateur.
  }
  return navigator.language?.toLowerCase().startsWith("en") ? "en" : "fr";
}

// Langue courante, lisible hors de React (appels à l'API, mise en forme).
let current: Language = initialLanguage();

export function getLanguage(): Language {
  return current;
}

export function locale(): string {
  return current === "en" ? "en-GB" : "fr-FR";
}

export function translate(key: MessageKey, vars?: Record<string, string | number>): string {
  let text = MESSAGES[current][key] ?? fr[key];
  for (const [name, value] of Object.entries(vars ?? {})) {
    text = text.replaceAll(`{${name}}`, String(value));
  }
  return text;
}

interface I18nValue {
  language: Language;
  setLanguage: (language: Language) => void;
  t: typeof translate;
}

const I18nContext = createContext<I18nValue | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [language, setLanguageState] = useState<Language>(current);

  useEffect(() => {
    document.documentElement.lang = language;
  }, [language]);

  const setLanguage = useCallback((next: Language) => {
    current = next;
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // idem
    }
    setLanguageState(next);
  }, []);

  // `t` change d'identité avec la langue : les composants se redessinent.
  const t = useCallback<typeof translate>((key, vars) => translate(key, vars), [language]); // eslint-disable-line react-hooks/exhaustive-deps

  return <I18nContext.Provider value={{ language, setLanguage, t }}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nValue {
  const value = useContext(I18nContext);
  if (!value) throw new Error("useI18n doit être utilisé dans I18nProvider");
  return value;
}

/** Bouton FR / EN : affiche la langue vers laquelle il bascule. */
export function LanguageSwitch({ className }: { className?: string }) {
  const { language, setLanguage, t } = useI18n();
  const other: Language = language === "fr" ? "en" : "fr";
  return (
    <button
      type="button"
      className={className ?? "button small"}
      lang={other}
      aria-label={t("lang.switchLabel")}
      onClick={() => setLanguage(other)}
    >
      {t("lang.switch")}
    </button>
  );
}
