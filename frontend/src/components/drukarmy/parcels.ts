import type { DrukArmyShipment } from '../../api/client';

/** PrintArmy does not have its report yet: it goes by itself, or waits for a person. */
const isGoing = ({ state }: DrukArmyShipment) => state !== 'none' && state !== 'there';

/** What will become of its report is known in a moment. */
export const goesNow = ({ state, reason }: DrukArmyShipment) => state === 'waiting' && reason === null;

/** How many units PrintArmy is yet to be told of. */
export const unitsOnTheWay = (shipments: DrukArmyShipment[]) =>
  shipments.filter(isGoing).reduce((sum, { quantity }) => sum + quantity, 0);
