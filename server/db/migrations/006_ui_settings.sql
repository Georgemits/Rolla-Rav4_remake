-- 006: PWA preferences kept on the server, shared by every device that opens the app (D-024).
-- One row per key; today only 'accent' (the colour id from Ρυθμίσεις → Εμφάνιση).
CREATE TABLE ui_settings (
    key         text PRIMARY KEY,
    value       jsonb NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
