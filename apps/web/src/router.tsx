import { createBrowserRouter } from 'react-router';
import { RequireSession } from './auth/RequireSession';
import { AppShell } from './layout/AppShell';
import { Dashboard } from './pages/Dashboard';
import { NotFound } from './pages/NotFound';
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
          ...routes
            .filter((r) => r.id !== 'dashboard' && r.id !== 'transactions')
            .map((r) => ({ path: r.path.slice(1), element: <SectionPage route={r} /> })),
          { path: '*', element: <NotFound /> },
        ],
      },
    ],
  },
]);
