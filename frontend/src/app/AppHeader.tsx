import Link from "next/link";

type AppHeaderProps = {
  active: "home" | "incident" | "history";
};

const navigation = [
  { href: "/home", label: "Home", id: "home" },
  { href: "/", label: "Current incident", id: "incident" },
  { href: "/history", label: "History", id: "history" },
] as const;

export default function AppHeader({ active }: AppHeaderProps) {
  return (
    <header className="topbar">
      <Link className="brand" href="/home" aria-label="ZEA home">
        <span>
          ZEA<span className="brand-sub"> / ON-CALL ENGINEER</span>
        </span>
      </Link>
      <div className="topbar-right">
        <nav className="primary-nav" aria-label="Main navigation">
          {navigation.map((item) => (
            <Link
              key={item.id}
              href={item.href}
              className="nav-link"
              aria-current={active === item.id ? "page" : undefined}
            >
              {item.label}
            </Link>
          ))}
        </nav>
      </div>
    </header>
  );
}
