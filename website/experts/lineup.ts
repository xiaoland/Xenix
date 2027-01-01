/** Only real advisers who agreed to be named. The section appears with the first one. Portraits go in public/images/experts/. */
export type Adviser = { name: string; institution: string; title: string; fields: string; credentials: string[]; portrait?: string };
export const lineup: Adviser[] = [];
