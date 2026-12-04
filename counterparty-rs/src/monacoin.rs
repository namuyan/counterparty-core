//! Monacoin address encoding for Monaparty.
//!
//! rust-bitcoin's `Address` only knows the Bitcoin networks (version bytes
//! 0x00/0x05, HRP `bc`/`tb`/`bcrt`). Monacoin uses other version bytes and
//! HRPs (Monacoin Core v0.20.4 `src/chainparams.cpp`), so addresses are
//! encoded and decoded here from the script itself.
//!
//! | network  | P2PKH | P2SH (SCRIPT_ADDRESS2) | old P2SH | HRP   |
//! |----------|-------|------------------------|----------|-------|
//! | mainnet  | 50    | 55                     | 5        | mona  |
//! | testnet4 | 111   | 117                    | 196      | tmona |
//! | regtest  | 111   | 117                    | 196      | rmona |
//!
//! Monaparty keys its networks by the upstream names: `mainnet` is Monacoin
//! mainnet and `testnet4` is Monacoin testnet4 (Monaparty testnet).
//! `testnet3` and `signet` are mapped to the testnet4 parameters.

use bitcoin::base58;
use bech32::{self, Hrp};
use bitcoin::blockdata::script::Script;
use bitcoin::ScriptBuf;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ChainParams {
    pub p2pkh: u8,
    pub p2sh: u8,
    pub old_p2sh: u8,
    pub hrp: &'static str,
}

pub const MAINNET: ChainParams = ChainParams {
    p2pkh: 50,
    p2sh: 55,
    old_p2sh: 5,
    hrp: "mona",
};
pub const TESTNET4: ChainParams = ChainParams {
    p2pkh: 111,
    p2sh: 117,
    old_p2sh: 196,
    hrp: "tmona",
};
pub const REGTEST: ChainParams = ChainParams {
    p2pkh: 111,
    p2sh: 117,
    old_p2sh: 196,
    hrp: "rmona",
};

pub fn params(network: &str) -> Result<ChainParams, String> {
    match network {
        "mainnet" => Ok(MAINNET),
        "testnet4" | "testnet3" | "signet" => Ok(TESTNET4),
        "regtest" => Ok(REGTEST),
        _ => Err("Invalid network value".to_string()),
    }
}

fn base58check(version: u8, hash: &[u8]) -> String {
    let mut payload = Vec::with_capacity(1 + hash.len());
    payload.push(version);
    payload.extend_from_slice(hash);
    base58::encode_check(&payload)
}

fn segwit(params: &ChainParams, version: u8, program: &[u8]) -> Result<String, String> {
    let hrp = Hrp::parse(params.hrp).map_err(|e| e.to_string())?;
    let fe = bech32::Fe32::try_from(version).map_err(|e| e.to_string())?;
    bech32::segwit::encode(hrp, fe, program).map_err(|e| e.to_string())
}

/// Encode a witness program as a bech32/bech32m address.
pub fn witness_address(params: &ChainParams, version: u8, program: &[u8]) -> Result<String, String> {
    segwit(params, version, program)
}

/// Address of a standard output script (P2PKH, P2SH, witness program).
pub fn script_to_address(script: &Script, params: &ChainParams) -> Result<String, String> {
    let bytes = script.as_bytes();
    if script.is_p2pkh() {
        return Ok(base58check(params.p2pkh, &bytes[3..23]));
    }
    if script.is_p2sh() {
        return Ok(base58check(params.p2sh, &bytes[2..22]));
    }
    if script.is_witness_program() {
        let version = match bytes[0] {
            0x00 => 0,
            op @ 0x51..=0x60 => op - 0x50,
            _ => return Err("Invalid witness version".to_string()),
        };
        return segwit(params, version, &bytes[2..]);
    }
    Err("Failed to derive address".to_string())
}

/// Output script of a Monacoin address string (inverse of `script_to_address`).
/// The old P2SH version byte is accepted as P2SH.
pub fn address_to_script(address: &str, params: &ChainParams) -> Result<ScriptBuf, String> {
    if let Ok((hrp, version, program)) = bech32::segwit::decode(address) {
        if hrp.as_str().to_ascii_lowercase() != params.hrp {
            return Err("Address is not valid for the specified network".to_string());
        }
        let mut bytes = Vec::with_capacity(2 + program.len());
        let v = version.to_u8();
        bytes.push(if v == 0 { 0x00 } else { 0x50 + v });
        bytes.push(program.len() as u8);
        bytes.extend_from_slice(&program);
        return Ok(ScriptBuf::from(bytes));
    }
    let decoded = base58::decode_check(address).map_err(|_| "Invalid address format".to_string())?;
    if decoded.len() != 21 {
        return Err("Invalid address format".to_string());
    }
    let (version, hash) = (decoded[0], &decoded[1..]);
    let mut bytes = Vec::with_capacity(25);
    if version == params.p2pkh {
        bytes.extend_from_slice(&[0x76, 0xa9, 0x14]);
        bytes.extend_from_slice(hash);
        bytes.extend_from_slice(&[0x88, 0xac]);
    } else if version == params.p2sh || version == params.old_p2sh {
        bytes.extend_from_slice(&[0xa9, 0x14]);
        bytes.extend_from_slice(hash);
        bytes.push(0x87);
    } else {
        return Err("Address is not valid for the specified network".to_string());
    }
    Ok(ScriptBuf::from(bytes))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn p2pkh(hash: [u8; 20]) -> ScriptBuf {
        let mut b = vec![0x76, 0xa9, 0x14];
        b.extend_from_slice(&hash);
        b.extend_from_slice(&[0x88, 0xac]);
        ScriptBuf::from(b)
    }

    #[test]
    fn mainnet_p2pkh_starts_with_m() {
        let a = script_to_address(&p2pkh([1u8; 20]), &MAINNET).unwrap();
        assert!(a.starts_with('M'), "{}", a);
        assert_eq!(address_to_script(&a, &MAINNET).unwrap(), p2pkh([1u8; 20]));
    }

    #[test]
    fn unspendable_round_trip() {
        // Monaparty mainnet burn address (counterparty-lib v9 config.py)
        let s = address_to_script("MMonapartyMMMMMMMMMMMMMMMMMMMUzGgh", &MAINNET).unwrap();
        assert_eq!(
            script_to_address(&s, &MAINNET).unwrap(),
            "MMonapartyMMMMMMMMMMMMMMMMMMMUzGgh"
        );
        let t = address_to_script("msVB7uMdzAwgQuph5pL8Zb7aiYgjYoFH1q", &TESTNET4).unwrap();
        assert_eq!(
            script_to_address(&t, &TESTNET4).unwrap(),
            "msVB7uMdzAwgQuph5pL8Zb7aiYgjYoFH1q"
        );
    }

    #[test]
    fn p2sh_uses_script_address2() {
        let mut b = vec![0xa9, 0x14];
        b.extend_from_slice(&[2u8; 20]);
        b.push(0x87);
        let a = script_to_address(&ScriptBuf::from(b), &MAINNET).unwrap();
        assert!(a.starts_with('P'), "{}", a);
    }

    #[test]
    fn p2wpkh_uses_mona_hrp() {
        let mut b = vec![0x00, 0x14];
        b.extend_from_slice(&[3u8; 20]);
        let s = ScriptBuf::from(b);
        let a = script_to_address(&s, &MAINNET).unwrap();
        assert!(a.starts_with("mona1q"), "{}", a);
        assert_eq!(address_to_script(&a, &MAINNET).unwrap(), s);
        assert!(address_to_script(&a, &TESTNET4).is_err());
        let t = script_to_address(&s, &TESTNET4).unwrap();
        assert!(t.starts_with("tmona1q"), "{}", t);
    }

    #[test]
    fn bitcoin_address_is_rejected() {
        assert!(address_to_script("1CounterpartyXXXXXXXXXXXXXXXUWLpVr", &MAINNET).is_err());
    }
}
