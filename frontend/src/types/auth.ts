import type { roles } from "../constants";
export type Role = keyof typeof roles;
export type User = {
  user_id: string;
  role: Role;
  permissions: ("trace" | "maintain")[];
};
