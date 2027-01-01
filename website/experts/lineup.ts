/**
 * Only real advisers who agreed to be named. Portraits go in public/images/experts/.
 * Until the first one is listed, production leaves the section out and rehearsals show marked gaps.
 */
export type Adviser = { name: string; institution: string; title: string; fields: string; credentials: string[]; portrait?: string };
export const lineup: Adviser[] = [];
