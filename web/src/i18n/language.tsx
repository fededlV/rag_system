import { createContext, type ReactNode, useContext, useLayoutEffect, useState } from "react";
import { type Language, MESSAGES, type Messages } from "./messages";

type LanguageState = {
  language: Language;
  setLanguage: (language: Language) => void;
  messages: Messages;
};

const LanguageContext = createContext<LanguageState | null>(null);

function preferredLanguage(): Language {
  return navigator.language.toLowerCase().startsWith("es") ? "es" : "en";
}

export function LanguageProvider({ children }: { children: ReactNode }) {
  const [language, setLanguage] = useState(preferredLanguage);
  useLayoutEffect(() => {
    document.documentElement.lang = language;
  }, [language]);
  return (
    <LanguageContext value={{ language, setLanguage, messages: MESSAGES[language] }}>
      {children}
    </LanguageContext>
  );
}

export function useLanguage(): LanguageState {
  const state = useContext(LanguageContext);
  if (!state) throw new Error("LanguageProvider is missing");
  return state;
}

const NAMES: Record<Language, string> = { es: "Español", en: "English" };

export function LanguageSelector() {
  const { language, setLanguage, messages } = useLanguage();
  return (
    <label className="flex items-center gap-2 text-sm">
      {messages.language}
      <select
        className="field py-1"
        value={language}
        onChange={(event) => setLanguage(event.target.value as Language)}
      >
        {Object.entries(NAMES).map(([value, name]) => (
          <option key={value} value={value} lang={value}>
            {name}
          </option>
        ))}
      </select>
    </label>
  );
}
