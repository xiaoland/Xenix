import { checkSources } from './boundaries.mjs'
import { checkServiceInputs } from './build-options.mjs'

checkSources()
await checkServiceInputs()
