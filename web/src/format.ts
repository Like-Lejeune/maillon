// Mise en forme des montants, nombres et dates dans la langue de l'interface.

import { locale } from "./i18n";

const MICRO = 1_000_000;

function credits(): Intl.NumberFormat {
  return new Intl.NumberFormat(locale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** Micro-crédits → « 12,40 » (fr) ou « 12.40 » (en). Le serveur compte en entiers. */
export function formatCredits(micro: number): string {
  return credits().format(micro / MICRO);
}

/** Dans le registre, une requête coûte souvent bien moins d'un centième de crédit :
 *  on montre alors les décimales utiles plutôt que « 0,00 ». */
function exact(): Intl.NumberFormat {
  return new Intl.NumberFormat(locale(), { minimumFractionDigits: 2, maximumFractionDigits: 6 });
}

export function formatCreditsExact(micro: number): string {
  return exact().format(micro / MICRO);
}

/** Montant signé : « + 10,00 » ou « − 1,86 » (vrai signe moins). */
export function formatSignedCredits(micro: number): string {
  const sign = micro < 0 ? "−" : "+";
  return `${sign} ${exact().format(Math.abs(micro) / MICRO)}`;
}

export function formatInteger(value: number): string {
  return new Intl.NumberFormat(locale()).format(value);
}

export function formatCompact(value: number): string {
  if (value < 10_000) return formatInteger(value);
  return new Intl.NumberFormat(locale(), { notation: "compact", maximumFractionDigits: 1 }).format(value);
}

export function formatDateTime(iso: string): string {
  return new Intl.DateTimeFormat(locale(), { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(
    new Date(iso),
  );
}

/** Date AAAA-MM-JJ en UTC, comme les jours renvoyés par /api/usage. */
export function isoDay(date: Date): string {
  return date.toISOString().slice(0, 10);
}
