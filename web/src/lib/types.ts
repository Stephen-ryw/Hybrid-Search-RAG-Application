export type Source = {
  n: number;
  source: string;
  page: number | string | null;
  snippet?: string;
};

export type UserMessage = { id: string; role: "user"; text: string };

export type AssistantMessage = {
  id: string;
  role: "assistant";
  question: string;
  text: string;
  sources: Source[];
  status: "streaming" | "done" | "error" | "stopped";
  error?: string;
};

export type Message = UserMessage | AssistantMessage;

export const MIN_QUESTION = 3;
export const MAX_QUESTION = 1000;
