import { requireNativeModule, requireOptionalNativeModule } from 'expo';

/** Coordinates relative to the oriented image, with its top-left corner at (0, 0). */
export interface CardlyGuide {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface CardlyMatch {
  id: string;
  score: number;
  accepted: boolean;
}

interface CardlyScannerModule {
  open(path: string): Promise<void>;
  sha256(path: string): Promise<string>;
  scan(uri: string, guide: CardlyGuide | null): Promise<CardlyMatch[]>;
  close(): Promise<void>;
}

function scanner(): CardlyScannerModule {
  return requireNativeModule<CardlyScannerModule>('CardlyScanner');
}

export function isAvailable(): boolean {
  return requireOptionalNativeModule<CardlyScannerModule>('CardlyScanner') !== null;
}

/** Memory-maps a completed local pack, replacing the current pack on success. */
export async function open(path: string): Promise<void> {
  await scanner().open(path);
}

/** Computes SHA-256 from a local file in bounded-size chunks. */
export async function sha256(path: string): Promise<string> {
  return scanner().sha256(path);
}

/** Recognizes a still image on a native worker and returns up to five candidates. */
export async function scan(uri: string, guide?: CardlyGuide): Promise<CardlyMatch[]> {
  return scanner().scan(uri, guide ?? null);
}

/** Releases the current pack. The same module can open another pack afterward. */
export async function close(): Promise<void> {
  await scanner().close();
}
