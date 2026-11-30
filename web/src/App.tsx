import { useAuth } from "./auth";
import { useI18n } from "./i18n";
import { Login } from "./pages/Login";
import { Register } from "./pages/Register";
import { Space } from "./pages/Space";
import { Link, Redirect, useRouter } from "./router";

export function App() {
  const { user, loading } = useAuth();
  const { path } = useRouter();
  const { t } = useI18n();

  if (loading) {
    return (
      <div className="center" role="status">
        {t("app.loading")}
      </div>
    );
  }

  switch (path) {
    case "/":
      return <Redirect to={user ? "/espace" : "/connexion"} />;
    case "/connexion":
    case "/login":
      return user ? <Redirect to="/espace" /> : <Login />;
    case "/inscription":
    case "/signup":
      return user ? <Redirect to="/espace" /> : <Register />;
    case "/espace":
    case "/dashboard":
      return user ? <Space /> : <Redirect to="/connexion" />;
    default:
      return (
        <div className="center">
          <h1>{t("app.notFound")}</h1>
          <Link to="/">{t("app.backHome")}</Link>
        </div>
      );
  }
}
