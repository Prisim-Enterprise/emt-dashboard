import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/outfit";
import "leaflet/dist/leaflet.css";
import "./styles.css";
import App from "./App";
import { useSession } from "./auth";
import { Login } from "./components/Login";
import { ForcedPasswordChange } from "./components/PasswordScreens";

/** Signed out: the login screen. Signed in: the app, which is remounted per user so no data leaks across logins. */
function Root() {
  const { session, notice } = useSession();
  if (!session) return <Login notice={notice} />;
  // A temporary password must be replaced before anything else: no app, no data, only this screen.
  if (session.user.must_change_password) return <ForcedPasswordChange user={session.user} />;
  return <App key={session.user.id} user={session.user} />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
