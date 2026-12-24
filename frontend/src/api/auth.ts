import { api } from "./client";
import type { User } from "../types";
export const me = (signal: AbortSignal) =>
  api<User>("/auth/me", "GET", undefined, signal);
export const logout = () => api<void>("/auth/logout", "POST");
export const signIn = (
  register: boolean,
  body: { username: string; password: string; invite_code?: string },
) => api<User>(register ? "/auth/register" : "/auth/login", "POST", body);
