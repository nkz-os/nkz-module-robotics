/**
 * Host slots:
 *   - `map-layer`: live SSE position, compass heading orientation (for `.glb`
 *     models) and ground-clamped trail for enrolled robots in Cesium.
 *   - `context-panel`: live state and assert-only E-Stop when a robot
 *     (`ManufacturingMachine`, category `robot`) is selected in the viewer.
 */
import '../i18n';
import type { ModuleViewerSlots } from '@nekazari/sdk';
import RobotContextPanel from '../components/slots/RobotContextPanel';
import RobotMapLayer from '../components/slots/RobotMapLayer';

const MODULE_ID = 'robotics';

export const moduleSlots: ModuleViewerSlots = {
  'map-layer': [
    {
      id: 'robotics-live-map-layer',
      moduleId: MODULE_ID,
      component: 'RobotMapLayer',
      priority: 10,
      localComponent: RobotMapLayer,
    },
  ],
  'layer-toggle': [],
  'context-panel': [
    {
      id: 'robotics-context-panel',
      moduleId: MODULE_ID,
      component: 'RobotContextPanel',
      priority: 10,
      localComponent: RobotContextPanel,
      showWhen: { entityType: ['ManufacturingMachine'] },
    },
  ],
  'bottom-panel': [],
  'entity-tree': [],
};

export default moduleSlots;
