import { createRouter, createWebHashHistory } from 'vue-router'
import { IS_REMOTE } from './lib/runtimeEndpoint'
import { remoteTabs } from './lib/remoteTabs'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/:pathMatch(.*)*', redirect: '/config' },
    {
      path: '/',
      redirect: '/config',
    },
    {
      path: '/config',
      name: 'config',
      component: IS_REMOTE ? () => import('./views/RemoteConfigView.vue') : () => import('./views/ConfigView.vue'),
    },
    {
      path: '/dashboard',
      name: 'dashboard',
      component: () => import('./views/DashboardView.vue'),
    },
    {
      path: '/offline-flash',
      name: 'offline-flash',
      component: () => import('./views/OfflineFlashView.vue'),
    },
    {
      path: '/online-flash',
      name: 'online-flash',
      component: () => import('./views/OnlineFlashView.vue'),
    },
    {
      path: '/remote-service',
      name: 'remote-service',
      component: () => import('./views/SiteAgentView.vue'),
    },
  ],
})

router.beforeEach(to => IS_REMOTE && !remoteTabs.has(String(to.name)) ? { name: 'dashboard' } : true)

export default router
