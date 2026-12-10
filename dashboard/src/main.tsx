import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "leaflet/dist/leaflet.css";
import "./styles.css";
import App from "./App";
import { useSession } from "./auth";
import { Login } from "./components/Login";

/** Signed out: the login screen. Signed in: the app, which is remounted per user so no data leaks across logins. */
function Root() {
  const { session, notice } = useSession();
  return session ? <App key={session.user.id} user={session.user} /> : <Login notice={notice} />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
