#!/usr/bin/env node
"use strict";
var os = require("os");
var fs = require("fs");
var platformKey = `${process.platform} ${os.arch()} ${os.endianness()}`;
var knownPlatforms = {
    "linux x64 LE": {
        "pkgName": "@icloudpd/linux-x64",
        "subPath": "bin/icloudpd" 
    },
    "linux arm64 LE": {
        "pkgName": "@icloudpd/linux-arm64",
        "subPath": "bin/icloudpd" 
    },
    "linux arm LE": {
        "pkgName": "@icloudpd/linux-arm",
        "subPath": "bin/icloudpd" 
    },
    "darwin x64 LE": {
        "pkgName": "@icloudpd/darwin-x64",
        "subPath": "bin/icloudpd" 
    },
    "darwin arm64 LE": {
        "pkgName": "@icloudpd/darwin-arm64",
        "subPath": "bin/icloudpd" 
    },
    "win32 x64 LE": {
        "pkgName": "@icloudpd/win32-x64",
        "subPath": "bin/icloudpd.exe" 
    }
};
if (platformKey in knownPlatforms) {
    var { pkgName, subPath } = knownPlatforms[platformKey];
    var binPath = require.resolve(`${pkgName}/${subPath}`);
    fs.chmodSync(binPath, 493);
    // icloudpd prints its own errors: an exception here would add a stack trace with the whole command
    // line, including --password
    var result = require("child_process").spawnSync(binPath, process.argv.slice(2), { stdio: "inherit" });
    if (result.error) {
        console.error(result.error.message);
    }
    // no status: it could not start, or a signal ended it
    process.exitCode = result.status === null ? 1 : result.status;
} else {
    throw new Error(`Unsupported platform: '${platformKey}'`);
}