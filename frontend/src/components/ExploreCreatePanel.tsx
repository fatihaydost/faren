import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import {
  ApiError,
  type ExploreStartRequest,
  type FetchTier,
} from "../api/sourcesClient";
import { useLocale, tx as txDirect } from "../i18n";
import { isSafeHttpUrl } from "../lib/format";
import {
  getBrowserUnavailableMessage,
  getInvalidPdfContentTypeMessage,
  isBrowserUnavailableMessage,
  isInvalidPdfContentTypeMessage,
} from "../lib/recordView";
import { AlertOctagonIcon, CompassIcon, RefreshIcon } from "./Icons";

export interface ExploreCreatePanelProps {
  readonly onSubmit: (payload: ExploreStartRequest) => Promise<unknown>;
  readonly onCancel: () => void;
  readonly isSubmitting?: boolean;
  readonly browserAvailable?: boolean;
}

type FetchTierChoice = "" | Exclude<FetchTier, "feed">;

type InvalidField = "name" | "url" | "goal" | null;

const MAX_SOURCE_NAME_LENGTH = 120;
const MAX_GOAL_LENGTH = 500;
const MAX_ERROR_MESSAGE_LENGTH = 240;

// Non-network example input hints assembled without raw scheme-slash literal.
const SEED_URL_PLACEHOLDER_TR = ["https:", "", "ornek.edu.tr", "duyurular"].join(
  "/",
);
const SEED_URL_PLACEHOLDER_EN = ["https:", "", "example.edu", "grants"].join(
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
      if (isBrowserUnavailableMessage(sanitized)) {
        return getBrowserUnavailableMessage();
      }
      if (isInvalidPdfContentTypeMessage(sanitized)) {
        return getInvalidPdfContentTypeMessage();
      }
      return sanitized;
    }
  }
  if (error instanceof Error) {
    const sanitized = sanitizeSingleLineMessage(error.message);
    if (sanitized !== null) {
      if (isBrowserUnavailableMessage(sanitized)) {
        return getBrowserUnavailableMessage();
      }
      if (isInvalidPdfContentTypeMessage(sanitized)) {
        return getInvalidPdfContentTypeMessage();
      }
      return sanitized;
    }
  }
  return txDirect(
    "Kaynak incelemesi başlatılamadı.",
    "Could not start source inspection.",
  );
}

export function ExploreCreatePanel({
  onSubmit,
  onCancel,
  isSubmitting = false,
  browserAvailable = true,
}: ExploreCreatePanelProps) {
  const { locale, tx } = useLocale();
  const headingId = useId();
  const nameInputId = useId();
  const urlInputId = useId();
  const goalInputId = useId();
  const fetchTierId = useId();
  const fetchTierHintId = useId();
  const errorAlertId = useId();

  const [name, setName] = useState("");
  const [seedUrl, setSeedUrl] = useState("");
  const [goal, setGoal] = useState("");
  const [fetchTier, setFetchTier] = useState<FetchTierChoice>("");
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

  useEffect(() => {
    if (!browserAvailable && fetchTier === "browser") {
      setFetchTier("");
    }
  }, [browserAvailable, fetchTier]);

  const busy = isSubmitting || localSubmitting;
  const effectiveFetchTier: FetchTierChoice =
    !browserAvailable && fetchTier === "browser" ? "" : fetchTier;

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
      setFormError(tx("Kaynak adı boş bırakılamaz.", "Source name is required."));
      return;
    }
    if (Array.from(trimmedName).length > MAX_SOURCE_NAME_LENGTH) {
      setInvalidField("name");
      setFormError(
        tx(
          `Kaynak adı en fazla ${MAX_SOURCE_NAME_LENGTH} karakter olabilir.`,
          `Source name can be at most ${MAX_SOURCE_NAME_LENGTH} characters.`,
        ),
      );
      return;
    }

    const trimmedUrl = seedUrl.trim();
    if (trimmedUrl.length === 0) {
      setInvalidField("url");
      setFormError(
        tx("Sayfa URL'si boş bırakılamaz.", "Page URL is required."),
      );
      return;
    }
    if (!isSafeHttpUrl(trimmedUrl)) {
      setInvalidField("url");
      setFormError(
        tx(
          "Geçerli bir http:// veya https:// sayfa adresi girin.",
          "Enter a valid http:// or https:// page URL.",
        ),
      );
      return;
    }
    if (hasUrlUserinfo(trimmedUrl)) {
      setInvalidField("url");
      setFormError(
        tx(
          "Sayfa URL'sinde kullanıcı adı veya parola (@) bulunamaz.",
          "Page URL cannot contain credentials (@).",
        ),
      );
      return;
    }

    const trimmedGoal = goal.trim();
    if (Array.from(trimmedGoal).length > MAX_GOAL_LENGTH) {
      setInvalidField("goal");
      setFormError(
        tx(
          `Takip açıklaması en fazla ${MAX_GOAL_LENGTH} karakter olabilir.`,
          `Tracking description can be at most ${MAX_GOAL_LENGTH} characters.`,
        ),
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
        fetch_tier: effectiveFetchTier === "" ? null : effectiveFetchTier,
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
        {tx("Yeni kaynak ekle", "Add new source")}
      </h1>
      <p className="explore-panel-lead">
        {tx(
          "İzlemek istediğiniz sayfanın adresini girin. Faren sayfa yapısını inceleyip örnek kayıtları onayınıza sunar.",
          "Enter the page URL you want to watch. Faren inspects the page structure and presents sample records for your approval.",
        )}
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
            {tx("Kaynak adı", "Source name")}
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
            placeholder={tx(
              "Örn: Üniversite Burs Duyuruları",
              "e.g. University Scholarship Board",
            )}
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
            {tx("Sayfa URL'si", "Page URL")}
          </label>
          <input
            id={urlInputId}
            name="seed-url"
            type="url"
            className="explore-input"
            required
            value={seedUrl}
            onChange={(event) => setSeedUrl(event.target.value)}
            placeholder={
              locale === "en"
                ? SEED_URL_PLACEHOLDER_EN
                : SEED_URL_PLACEHOLDER_TR
            }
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
            {tx(
              "Ne takip edilsin? (isteğe bağlı)",
              "What should be tracked? (optional)",
            )}
          </label>
          <textarea
            id={goalInputId}
            name="explore-goal"
            className="explore-textarea"
            rows={2}
            maxLength={MAX_GOAL_LENGTH}
            value={goal}
            onChange={(event) => setGoal(event.target.value)}
            placeholder={tx(
              "Örn: Burs başlıkları, son başvuru tarihleri ve aylık tutarlar",
              "e.g. Grant titles, deadlines, and monthly stipends",
            )}
            disabled={busy}
            aria-invalid={invalidField === "goal" ? true : undefined}
            aria-describedby={
              invalidField === "goal" && formError !== null
                ? errorAlertId
                : undefined
            }
          />
        </div>

        <div className="explore-field">
          <label className="explore-field-label" htmlFor={fetchTierId}>
            {tx(
              "Sayfa okuma yöntemi (isteğe bağlı)",
              "Page reading mode (optional)",
            )}
          </label>
          <select
            id={fetchTierId}
            name="fetch-tier"
            className="explore-select"
            value={effectiveFetchTier}
            onChange={(event) => {
              const value = event.target.value;
              if (
                value === "" ||
                value === "browser" ||
                value === "pdf" ||
                value === "static_http"
              ) {
                setFetchTier(value);
              }
            }}
            disabled={busy}
            aria-describedby={fetchTierHintId}
          >
            <option value="">
              {tx("Otomatik (önerilen)", "Auto (recommended)")}
            </option>
            <option value="browser" disabled={!browserAvailable}>
              {tx("Dinamik sayfa (Tarayıcı)", "Dynamic page (Browser)")}
            </option>
            <option value="pdf">{tx("PDF belgesi", "PDF document")}</option>
            <option value="static_http">
              {tx("Standart web sayfası", "Standard web page")}
            </option>
          </select>
          <p
            id={fetchTierHintId}
            className="explore-field-hint"
            data-browser-available={browserAvailable ? "true" : "false"}
          >
            {browserAvailable
              ? tx(
                  "Çoğu site için Otomatik yeterlidir. Yalnızca JavaScript ile yüklenen sayfalarda Tarayıcı seçeneğini kullanın.",
                  "Auto works for most sites. Choose Browser only for pages that require JavaScript to load records.",
                )
              : tx(
                  "Tarayıcı seçeneği şu anda kapalı (tarayıcı görüntüsü hazır değil). Etkinleştirmek için önce tarayıcı görüntüsünü oluşturun.",
                  "Browser mode is currently unavailable (browser image not built). Build the browser image first to enable it.",
                )}
          </p>
        </div>

        <div className="explore-actions">
          <button
            type="submit"
            className="btn primary"
            disabled={busy}
            aria-busy={busy}
          >
            {busy ? <RefreshIcon className="spin" /> : <CompassIcon />}
            <span>
              {busy
                ? tx("Başlatılıyor…", "Starting…")
                : tx("Sayfayı incele", "Inspect page")}
            </span>
          </button>

          <button
            type="button"
            className="btn quiet"
            onClick={onCancel}
            disabled={busy}
          >
            {tx("Vazgeç", "Cancel")}
          </button>
        </div>
      </form>
    </section>
  );
}
