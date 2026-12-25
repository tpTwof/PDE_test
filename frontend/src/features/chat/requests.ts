export function clearSubmittedDraft(draft: string, submitted: string) {
  return draft.trim() === submitted ? "" : draft;
}

export function restoreDraft(draft: string, question: string) {
  return draft || question;
}

export class PreviewRequests {
  private seq = 0;

  cancel() {
    this.seq++;
  }

  async load<T>(
    request: () => Promise<T>,
    show: (value: T) => void,
    fail: () => void,
  ) {
    const seq = ++this.seq;
    try {
      const value = await request();
      if (seq === this.seq) show(value);
    } catch {
      if (seq === this.seq) fail();
    }
  }
}
