import type { DrukArmyShipment } from '../../api/client';

/** What will become of its report is known in a moment. */
export const goesNow = ({ state, reason }: DrukArmyShipment) => state === 'waiting' && reason === null;

/** How many units PrintArmy will be told of whatever is pressed: a refused report and one asked about wait for a person. */
export const unitsOnTheWay = (shipments: DrukArmyShipment[]) =>
  shipments.filter(({ state }) => state === 'waiting').reduce((sum, { quantity }) => sum + quantity, 0);
