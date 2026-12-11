import { useEffect, useId, useState, type FormEvent } from "react";

import type {
  FeedbackCreateRequest,
  FeedbackDTO,
  FeedbackVote,
} from "../api/sourcesClient";
import { ThumbsDownIcon, ThumbsUpIcon } from "./Icons";

export interface FeedbackControlsProps {
  readonly sourceId: string;
  readonly recordKey: string;
  readonly radarId?: string | null;
  readonly eventId?: string | null;
  readonly briefId?: string | null;
  readonly feedback: FeedbackDTO | null;
  readonly busy?: boolean;
  readonly onSubmit: (body: FeedbackCreateRequest) => void | Promise<unknown>;
  readonly onDelete: (
    feedbackId: string,
    sourceId: string,
    recordKey: string,
  ) => void | Promise<unknown>;
}

const MAX_FEEDBACK_NOTE_LENGTH = 280;

function invokeCallbackSafely(result: void | Promise<unknown>): void {
  if (result !== undefined && typeof result.then === "function") {
    void result.catch(() => undefined);
  }
}

export function FeedbackControls({
  sourceId,
  recordKey,
  radarId = null,
  eventId = null,
  briefId = null,
  feedback,
  busy = false,
  onSubmit,
  onDelete,
}: FeedbackControlsProps) {
  const noteInputId = useId();
  const noteErrorId = useId();

  const [noteDraft, setNoteDraft] = useState(feedback?.note ?? "");
  const [noteError, setNoteError] = useState<string | null>(null);

  const feedbackId = feedback?.feedback_id ?? null;
  const feedbackNote = feedback?.note ?? "";

  useEffect(() => {
    setNoteDraft(feedbackNote);
    setNoteError(null);
  }, [sourceId, recordKey, feedbackId, feedbackNote]);

  const activeVote: FeedbackVote | null = feedback?.vote ?? null;

  const buildPayload = (
    vote: FeedbackVote,
    rawNote: string,
  ): FeedbackCreateRequest => {
    const trimmedNote = rawNote.trim();
    return {
      source_id: sourceId,
      record_key: recordKey,
      vote,
      note: trimmedNote.length > 0 ? trimmedNote : null,
      event_id: eventId ?? feedback?.event_id ?? null,
      brief_id: briefId ?? feedback?.brief_id ?? null,
    };
  };

  const handleVoteClick = (vote: FeedbackVote): void => {
    if (busy) {
      return;
    }

    if (feedback !== null && feedback.vote === vote) {
      setNoteError(null);
      invokeCallbackSafely(onDelete(feedback.feedback_id, sourceId, recordKey));
      return;
    }

    const candidateNote = feedback !== null ? noteDraft : "";
    if (Array.from(candidateNote.trim()).length > MAX_FEEDBACK_NOTE_LENGTH) {
      setNoteError(
        `Not en fazla ${MAX_FEEDBACK_NOTE_LENGTH} karakter olabilir.`,
      );
      return;
    }

    setNoteError(null);
    invokeCallbackSafely(onSubmit(buildPayload(vote, candidateNote)));
  };

  const handleNoteSubmit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    if (busy || feedback === null) {
      return;
    }

    const trimmed = noteDraft.trim();
    if (Array.from(trimmed).length > MAX_FEEDBACK_NOTE_LENGTH) {
      setNoteError(
        `Not en fazla ${MAX_FEEDBACK_NOTE_LENGTH} karakter olabilir.`,
      );
      return;
    }

    setNoteError(null);
    invokeCallbackSafely(onSubmit(buildPayload(feedback.vote, trimmed)));
  };

  return (
    <div
      className="feedback-controls"
      role="group"
      aria-label="İlgililik geri bildirimi"
      data-source-id={sourceId}
      data-record-key={recordKey}
      data-radar-id={radarId ?? undefined}
    >
      <div className="feedback-votes">
        <button
          type="button"
          className={
            activeVote === "up"
              ? "btn quiet feedback-btn feedback-btn--up is-active"
              : "btn quiet feedback-btn feedback-btn--up"
          }
          aria-pressed={activeVote === "up"}
          disabled={busy}
          onClick={() => handleVoteClick("up")}
        >
          <ThumbsUpIcon />
          <span>İlgili</span>
        </button>

        <button
          type="button"
          className={
            activeVote === "down"
              ? "btn quiet feedback-btn feedback-btn--down is-active"
              : "btn quiet feedback-btn feedback-btn--down"
          }
          aria-pressed={activeVote === "down"}
          disabled={busy}
          onClick={() => handleVoteClick("down")}
        >
          <ThumbsDownIcon />
          <span>İlgisiz</span>
        </button>
      </div>

      {feedback !== null ? (
        <form className="feedback-note-form" onSubmit={handleNoteSubmit}>
          <label className="sr-only" htmlFor={noteInputId}>
            Not ekle
          </label>
          <input
            id={noteInputId}
            name="feedback-note"
            type="text"
            className="feedback-note-input"
            maxLength={MAX_FEEDBACK_NOTE_LENGTH}
            value={noteDraft}
            onChange={(event) => {
              setNoteDraft(event.target.value);
              if (noteError !== null) {
                setNoteError(null);
              }
            }}
            placeholder="Kısa not (isteğe bağlı)…"
            disabled={busy}
            autoComplete="off"
            aria-invalid={noteError !== null ? true : undefined}
            aria-describedby={noteError !== null ? noteErrorId : undefined}
          />
          <button
            type="submit"
            className="btn quiet feedback-note-save"
            disabled={busy}
          >
            Kaydet
          </button>
          {noteError !== null ? (
            <p id={noteErrorId} className="feedback-note-error" role="alert">
              {noteError}
            </p>
          ) : null}
        </form>
      ) : null}
    </div>
  );
}
