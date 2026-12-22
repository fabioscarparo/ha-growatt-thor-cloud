import type { HomeAssistant } from "./types";

/** What Home Assistant rejects a failed action with. */
interface ActionError {
  /** Always in English, and prefixed for refused values ("Validation error: ..."). */
  message?: string;
  /** The integration's own message: its key and values, to show in the user's language. */
  translation_domain?: string;
  translation_key?: string;
  translation_placeholders?: Record<string, string>;
}

/**
 * The reason of a failed action in the user's language, or in English when the error has
 * no translation. Home Assistant shows it by itself, in a notification, for the actions
 * called without `notifyOnError: false`: this is for messages shown elsewhere.
 */
export async function errorMessage(hass: HomeAssistant, err: unknown): Promise<string> {
  const { message, translation_domain, translation_key, translation_placeholders } = (err ?? {}) as ActionError;
  if (translation_domain && translation_key && hass.loadBackendTranslation) {
    try {
      const localize = await hass.loadBackendTranslation("exceptions", translation_domain);
      const text = localize(
        `component.${translation_domain}.exceptions.${translation_key}.message`,
        translation_placeholders,
      );
      if (text) {
        return text;
      }
    } catch {
      // Texts not available: the English message says the same.
    }
  }
  return message ?? String(err);
}
