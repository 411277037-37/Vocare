import type { Plugin } from 'vite';
export function productionApiUrl(environment: Record<string, string | undefined>, production: boolean): string;
export function productionFrameworkBases(): Plugin;
