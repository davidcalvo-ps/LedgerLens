import { createBrowserRouter } from 'react-router';
import { RequireSession } from './auth/RequireSession';
import { AppShell } from './layout/AppShell';
import { Billing } from './pages/Billing';
import { Dashboard } from './pages/Dashboard';
import { Imports } from './pages/Imports';
import { NotFound } from './pages/NotFound';
import { Scenarios } from './pages/Scenarios';
import { SectionPage } from './pages/SectionPage';
import { SignIn } from './pages/SignIn';
import { Transactions } from './pages/Transactions';
import { routes } from './routes';

export const router = createBrowserRouter([
  { path: '/sign-in', element: <SignIn /> },
  {
    element: <RequireSession />,
    children: [
      {
        path: '/',
        element: <AppShell />,
        children: [
          { index: true, element: <Dashboard /> },
          { path: 'transactions', element: <Transactions /> },
          { path: 'imports', element: <Imports /> },
          { path: 'invoices', element: <Billing /> },
          { path: 'scenarios', element: <Scenarios /> },
          ...routes
            .filter((r) => !['dashboard', 'transactions', 'imports', 'invoices', 'scenarios'].includes(r.id))
            .map((r) => ({ path: r.path.slice(1), element: <SectionPage route={r} /> })),
          { path: '*', element: <NotFound /> },
        ],
      },
    ],
  },
]);
