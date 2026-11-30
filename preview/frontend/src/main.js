import {createApp} from 'vue'
import App from './App.vue'
import LiveDesk from './LiveDesk.vue'
import './style.css'
createApp(['/v2','/v2/'].includes(location.pathname) ? LiveDesk : App).mount('#app')
