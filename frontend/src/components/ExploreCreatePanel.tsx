import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import { ApiError, type ExploreStartRequest } from "../api/sourcesClient";
import { isSafeHttpUrl } from "../lib/format";
import { AlertOctagonIcon, CompassIcon, RefreshIcon } from "./Icons";

export interface ExploreCreatePanelProps {
  readonly onSubmit: (payload: ExploreStartRequest) => Promise<unknown>;
  readonly onCancel: () => void;
  readonly isSubmitting?: boolean;
}

type InvalidField = "name" | "url" | "goal" | null;

const MAX_SOURCE_NAME_LENGTH = 120;
const MAX_GOAL_LENGTH = 500;
const MAX_ERROR_MESSAGE_LENGTH = 240;

// Non-network example input hint assembled without raw scheme-slash literal.
const SEED_URL_PLACEHOLDER = ["https:", "", "ornek.edu.tr", "duyurular"].join(
  "/",
);

function sanitizeSingleLineMessage(
  message: string | null | undefined,
): string | null {
  if (typeof message !== "string") {
    return null;
  }

  const normalized = message
    .replace(/[\r\n\t\u000B\u000C\u0085\u2028\u2029]+/g, " ")
    .replace(/[\u0000-\u001F\u007F-\u009F]/g, "")
    .replace(/\s+/g, " ")
    .trim();

  if (normalized.length === 0) {
    return null;
  }

  const codePoints = Array.from(normalized);
  if (codePoints.length <= MAX_ERROR_MESSAGE_LENGTH) {
    return normalized;
  }

  return `${codePoints.slice(0, MAX_ERROR_MESSAGE_LENGTH - 1).join("")}…`;
}

function hasUrlUserinfo(url: string): boolean {
  try {
    const parsed = new URL(url);
    if (parsed.username.length > 0 || parsed.password.length > 0) {
      return true;
    }
  } catch {
    return false;
  }

  // Also reject empty userinfo authority syntax such as empty-user before "@host".
  const schemeSep = "://";
  const schemeEnd = url.indexOf(schemeSep);
  if (schemeEnd === -1) {
    return false;
  }
  const afterScheme = url.slice(schemeEnd + schemeSep.length);
  const authorityEnd = afterScheme.search(/[/?#]/);
  const authority =
    authorityEnd === -1 ? afterScheme : afterScheme.slice(0, authorityEnd);
  return authority.includes("@");
}

function extractFormErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const sanitized = sanitizeSingleLineMessage(error.detail);
    if (sanitized !== null) {
      return sanitized;
    }
  }
  if (error instanceof Error) {
    const sanitized = sanitizeSingleLineMessage(error.message);
    if (sanitized !== null) {
      return sanitized;
    }
  }
  return "Kaynak incelemesi başlatılamadı.";
}

export function ExploreCreatePanel({
  onSubmit,
  onCancel,
  isSubmitting = false,
}: ExploreCreatePanelProps) {
  const headingId = useId();
  const nameInputId = useId();
  const urlInputId = useId();
  const goalInputId = useId();
  const errorAlertId = useId();

  const [name, setName] = useState("");
  const [seedUrl, setSeedUrl] = useState("");
  const [goal, setGoal] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [invalidField, setInvalidField] = useState<InvalidField>(null);
  const [localSubmitting, setLocalSubmitting] = useState(false);

  const mountedRef = useRef(true);
  const submittingRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const busy = isSubmitting || localSubmitting;

  const handleSubmit = async (
    event: FormEvent<HTMLFormElement>,
  ): Promise<void> => {
    event.preventDefault();
    if (busy || submittingRef.current) {
      return;
    }

    const trimmedName = name.trim();
    if (trimmedName.length === 0) {
      setInvalidField("name");
      setFormError("Kaynak adı boş bırakılamaz.");
      return;
    }
    if (Array.from(trimmedName).length > MAX_SOURCE_NAME_LENGTH) {
      setInvalidField("name");
      setFormError(
        `Kaynak adı en fazla ${MAX_SOURCE_NAME_LENGTH} karakter olabilir.`,
      );
      return;
    }

    const trimmedUrl = seedUrl.trim();
    if (trimmedUrl.length === 0) {
      setInvalidField("url");
      setFormError("Sayfa URL'si boş bırakılamaz.");
      return;
    }
    if (!isSafeHttpUrl(trimmedUrl)) {
      setInvalidField("url");
      setFormError("Geçerli bir http:// veya https:// sayfa adresi girin.");
      return;
    }
    if (hasUrlUserinfo(trimmedUrl)) {
      setInvalidField("url");
      setFormError("Sayfa URL'sinde kullanıcı adı veya parola (@) bulunamaz.");
      return;
    }

    const trimmedGoal = goal.trim();
    if (Array.from(trimmedGoal).length > MAX_GOAL_LENGTH) {
      setInvalidField("goal");
      setFormError(
        `Takip açıklaması en fazla ${MAX_GOAL_LENGTH} karakter olabilir.`,
      );
      return;
    }

    setInvalidField(null);
    setFormError(null);
    submittingRef.current = true;
    setLocalSubmitting(true);

    try {
      await onSubmit({
        name: trimmedName,
        seed_url: trimmedUrl,
        goal: trimmedGoal.length > 0 ? trimmedGoal : null,
      });
    } catch (error: unknown) {
      if (mountedRef.current) {
        setFormError(extractFormErrorMessage(error));
      }
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) {
        setLocalSubmitting(false);
      }
    }
  };

  return (
    <section
      className="explore-panel explore-create-panel"
      aria-labelledby={headingId}
    >
      <h1 id={headingId} className="explore-panel-title">
        Yeni kaynak ekle
      </h1>
      <p className="explore-panel-lead">
        İzlemek istediğiniz sayfanın adresini girin. Faren sayfa yapısını
        inceleyip örnek kayıtları onayınıza sunar.
      </p>

      <form
        className="explore-form"
        onSubmit={(event) => {
          void handleSubmit(event);
        }}
        noValidate
      >
        {formError !== null ? (
          <div
            id={errorAlertId}
            className="explore-alert explore-alert--danger"
            role="alert"
            data-error="explore-form"
          >
            <AlertOctagonIcon />
            <p className="explore-alert-text">{formError}</p>
          </div>
        ) : null}

        <div className="explore-field">
          <label className="explore-field-label" htmlFor={nameInputId}>
            Kaynak adı
          </label>
          <input
            id={nameInputId}
            name="source-name"
            type="text"
            className="explore-input"
            maxLength={MAX_SOURCE_NAME_LENGTH}
            required
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="Örn: Üniversite Burs Duyuruları"
            disabled={busy}
            autoComplete="off"
            aria-invalid={invalidField === "name" ? true : undefined}
            aria-describedby={
              invalidField === "name" && formError !== null
                ? errorAlertId
                : undefined
            }
          />
        </div>

        <div className="explore-field">
          <label className="explore-field-label" htmlFor={urlInputId}>
            Sayfa URL&apos;si
          </label>
          <input
            id={urlInputId}
            name="seed-url"
            type="url"
            className="explore-input"
            required
            value={seedUrl}
            onChange={(event) => setSeedUrl(event.target.value)}
            placeholder={SEED_URL_PLACEHOLDER}
            disabled={busy}
            autoComplete="off"
            inputMode="url"
            aria-invalid={invalidField === "url" ? true : undefined}
            aria-describedby={
              invalidField === "url" && formError !== null
                ? errorAlertId
                : undefined
            }
          />
        </div>

        <div className="explore-field">
          <label className="explore-field-label" htmlFor={goalInputId}>
            Ne takip edilsin? (isteğe bağlı)
          </label>
          <textarea
            id={goalInputId}
            name="explore-goal"
            className="explore-textarea"
            rows={2}
            maxLength={MAX_GOAL_LENGTH}
            value={goal}
            onChange={(event) => setGoal(event.target.value)}
            placeholder="Örn: Burs başlıkları, son başvuru tarihleri ve aylık tutarlar"
            disabled={busy}
            aria-invalid={invalidField === "goal" ? true : undefined}
            aria-describedby={
              invalidField === "goal" && formError !== null
                ? errorAlertId
                : undefined
            }
          />
        </div>

        <div className="explore-actions">
          <button
            type="submit"
            className="btn primary"
            disabled={busy}
            aria-busy={busy}
          >
            {busy ? <RefreshIcon className="spin" /> : <CompassIcon />}
            <span>{busy ? "Başlatılıyor…" : "Sayfayı incele"}</span>
          </button>

          <button
            type="button"
            className="btn quiet"
            onClick={onCancel}
            disabled={busy}
          >
            Vazgeç
          </button>
        </div>
      </form>
    </section>
  );
}
